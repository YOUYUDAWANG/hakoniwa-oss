import SwiftUI

struct DownloadsView: View {
    private enum Scope: String, CaseIterable, Identifiable {
        case pinned = "我下载的"
        case allPlayable = "全部可听"
        var id: String { rawValue }
    }

    @Bindable var store: YinqiStore
    @State private var confirmClearAuto = false
    @State private var scope: Scope = .pinned

    private let budgetOptions = AudioCacheManager.budgetOptionsGB

    private var displayedSongs: [Song] {
        switch scope {
        case .pinned:
            guard !store.cache.pinnedSongIDs.isEmpty else { return [] }
            return store.database.downloadedSongs()
        case .allPlayable:
            guard !store.cache.cachedSongIDs.isEmpty else { return [] }
            return store.database.allPlayableOfflineSongs()
        }
    }

    var body: some View {
        List {
            Section {
                storageHeader
                    .listRowBackground(Color.clear)
                    .listRowSeparator(.hidden)
            }

            if !store.cache.activeDownloads.isEmpty || !store.cache.pendingQueue.isEmpty {
                Section {
                    HStack {
                        Text("下载中 \(store.cache.activeDownloads.count) · 排队 \(store.cache.pendingQueue.count)")
                            .font(.subheadline.monospacedDigit())
                            .foregroundStyle(YinqiTheme.secondary)
                        Spacer()
                        Button(store.cache.isPaused ? "继续" : "暂停") {
                            store.cache.isPaused ? store.cache.resumeAll() : store.cache.pauseAll()
                        }
                        .font(.subheadline.weight(.medium))
                    }
                    .listRowBackground(Color.clear)

                    ForEach(store.cache.activeDownloads + store.cache.pendingQueue.prefix(10)) { task in
                        HStack {
                            VStack(alignment: .leading, spacing: 2) {
                                Text(task.song.title).font(.subheadline).lineLimit(1)
                                Text(task.song.artist).font(.caption).foregroundStyle(YinqiTheme.secondary).lineLimit(1)
                            }
                            Spacer()
                            if store.cache.activeDownloads.contains(where: { $0.id == task.id }) {
                                ProgressView().controlSize(.small)
                            } else {
                                Text("等待").font(.caption).foregroundStyle(YinqiTheme.tertiary)
                            }
                        }
                        .listRowBackground(Color.clear)
                    }
                } header: {
                    Text("下载队列")
                }
            }

            if !store.cache.failedDownloads.isEmpty {
                Section {
                    HStack {
                        Text("\(store.cache.failedDownloads.count) 首下载失败")
                            .font(.subheadline.monospacedDigit())
                            .foregroundStyle(YinqiTheme.secondary)
                        Spacer()
                        Button("全部重试") {
                            if !store.player.network.isOnline {
                                store.showToast("当前离线，联网后再试")
                                return
                            }
                            if store.cache.isPaused { store.cache.resumeAll() }
                            store.cache.retryFailedDownloads()
                            if store.cache.wifiOnlyDownloads && !store.player.network.isUnmetered {
                                store.showToast("当前为蜂窝网络，已加入 Wi-Fi 下载队列")
                            }
                        }
                        .font(.subheadline.weight(.medium))
                        Button("清除") {
                            store.cache.clearFailedDownloads()
                        }
                        .font(.subheadline)
                        .foregroundStyle(YinqiTheme.secondary)
                    }
                    .listRowBackground(Color.clear)

                    ForEach(store.cache.failedDownloads) { task in
                        HStack {
                            VStack(alignment: .leading, spacing: 2) {
                                Text(task.song.title).font(.subheadline).lineLimit(1)
                                Text(task.song.artist).font(.caption).foregroundStyle(YinqiTheme.secondary).lineLimit(1)
                                if let reason = task.errorMessage, !reason.isEmpty {
                                    Text(reason)
                                        .font(.caption2)
                                        .foregroundStyle(YinqiTheme.secondary)
                                        .lineLimit(2)
                                }
                            }
                            Spacer()
                            Button("重试") {
                                if !store.player.network.isOnline {
                                    store.showToast("当前离线，联网后再试")
                                    return
                                }
                                if store.cache.isPaused { store.cache.resumeAll() }
                                store.cache.retryDownload(task.song)
                                if store.cache.wifiOnlyDownloads && !store.player.network.isUnmetered {
                                    store.showToast("当前为蜂窝网络，已加入 Wi-Fi 下载队列")
                                }
                            }
                            .font(.caption.weight(.semibold))
                        }
                        .listRowBackground(Color.clear)
                    }
                } header: {
                    Text("下载失败")
                }
            }

            Section {
                Picker("离线范围", selection: $scope) {
                    Text("我下载的 (\(store.cache.summary.pinnedCount))").tag(Scope.pinned)
                    Text("全部可听 (\(store.cache.summary.totalCount))").tag(Scope.allPlayable)
                }
                .pickerStyle(.segmented)
                .labelsHidden()
                .listRowBackground(Color.clear)
                .listRowSeparator(.hidden)

                let songs = displayedSongs
                if !songs.isEmpty {
                    Button {
                        store.player.replaceQueue(songs, at: 0, shuffled: true, playSource: "library")
                    } label: {
                        HStack(spacing: 8) {
                            Image(systemName: "shuffle")
                                .font(.subheadline.weight(.semibold))
                            Text("随机播放本机离线（\(songs.count) 首）")
                                .font(.subheadline.weight(.semibold))
                        }
                        .foregroundStyle(YinqiTheme.primaryButtonFg)
                        .frame(maxWidth: .infinity)
                        .padding(.vertical, 11)
                        .background(YinqiTheme.primaryButtonBg, in: .capsule)
                    }
                    .buttonStyle(.plain)
                    .listRowBackground(Color.clear)
                    .listRowSeparator(.hidden)
                }

                if songs.isEmpty {
                    ContentUnavailableView(
                        scope == .pinned ? "暂无下载" : "暂无可离线曲目",
                        systemImage: "arrow.down.circle",
                        description: Text(scope == .pinned ? "在歌曲的更多菜单中选择下载到本机" : "听过的歌曲会自动缓存，或手动下载到本机")
                    )
                    .listRowBackground(Color.clear)
                    .listRowSeparator(.hidden)
                }
                ForEach(Array(songs.enumerated()), id: \.element.id) { idx, song in
                    SongRow(song: song, store: store, playSource: "library") {
                        store.player.replaceQueue(songs, at: idx, playSource: "library")
                    }
                    .listRowBackground(Color.clear)
                    .listRowSeparatorTint(YinqiTheme.hairline)
                }
            }

            Section("储存设置") {
                Picker("空间上限", selection: Binding(
                    get: { store.cache.maxBudgetGB },
                    set: { store.cache.maxBudgetGB = $0 }
                )) {
                    ForEach(budgetOptions, id: \.self) { gb in
                        Text("\(gb) GB").tag(gb)
                    }
                }
                .listRowBackground(Color.clear)

                Toggle("仅在 Wi-Fi 下下载", isOn: Binding(
                    get: { store.cache.wifiOnlyDownloads },
                    set: { store.cache.wifiOnlyDownloads = $0 }
                ))
                .tint(YinqiTheme.toggleTrack)
                .listRowBackground(Color.clear)

                Toggle("Wi-Fi 下自动存喜欢的歌", isOn: Binding(
                    get: { store.cache.autoPinFavorites },
                    set: {
                        store.cache.autoPinFavorites = $0
                        if $0 { store.cache.syncAutoPinFavorites(store.favorites, network: store.player.network) }
                    }
                ))
                .tint(YinqiTheme.toggleTrack)
                .listRowBackground(Color.clear)

                if store.cache.summary.autoCount > 0 {
                    Button(role: .destructive) {
                        confirmClearAuto = true
                    } label: {
                        Text("清空自动缓存（\(formatBytes(store.cache.summary.autoBytes))）")
                    }
                    .listRowBackground(Color.clear)
                }
            }
        }
        .listStyle(.plain)
        .scrollContentBackground(.hidden)
        .background(YinqiTheme.canvas.ignoresSafeArea())
        .safeAreaPadding(.bottom, 100)
        .navigationTitle("已下载")
        .confirmationDialog("清空自动缓存？", isPresented: $confirmClearAuto, titleVisibility: .visible) {
            Button("清空自动缓存（保留我下载的）", role: .destructive) {
                store.cache.clearAutoCache()
                store.showToast("已清空自动缓存")
            }
            Button("取消", role: .cancel) {}
        }
    }

    private var storageHeader: some View {
        let budget = Double(max(1, store.cache.maxBudgetGB)) * 1_073_741_824
        let pinnedRatio = min(1, Double(store.cache.summary.pinnedBytes) / budget)
        let autoRatio = min(max(0, 1 - pinnedRatio), Double(store.cache.summary.autoBytes) / budget)
        return VStack(alignment: .leading, spacing: 10) {
            HStack(alignment: .firstTextBaseline) {
                Text(formatBytes(store.cache.summary.totalBytes))
                    .font(.title2.weight(.bold).monospacedDigit())
                Text("/ \(store.cache.maxBudgetGB) GB")
                    .font(.subheadline.monospacedDigit())
                    .foregroundStyle(YinqiTheme.secondary)
                Spacer()
            }
            GeometryReader { geo in
                ZStack(alignment: .leading) {
                    Capsule().fill(YinqiTheme.surfaceSubtle)
                    HStack(spacing: 2) {
                        if pinnedRatio > 0 {
                            Capsule().fill(YinqiTheme.primary).frame(width: max(4, geo.size.width * pinnedRatio))
                        }
                        if autoRatio > 0 {
                            Capsule().fill(YinqiTheme.secondary.opacity(0.45)).frame(width: max(4, geo.size.width * autoRatio))
                        }
                    }
                }
            }
            .frame(height: 8)
            VStack(spacing: 6) {
                HStack(spacing: 8) {
                    Circle().fill(YinqiTheme.primary).frame(width: 8, height: 8)
                    Text("我下载的")
                        .font(.caption)
                        .foregroundStyle(YinqiTheme.secondary)
                    Spacer()
                    Text("\(formatBytes(store.cache.summary.pinnedBytes)) · \(store.cache.summary.pinnedCount) 首")
                        .font(.caption.monospacedDigit())
                        .foregroundStyle(YinqiTheme.primary)
                }
                HStack(spacing: 8) {
                    Circle().fill(YinqiTheme.secondary.opacity(0.45)).frame(width: 8, height: 8)
                    Text("自动缓存")
                        .font(.caption)
                        .foregroundStyle(YinqiTheme.secondary)
                    Spacer()
                    Text("\(formatBytes(store.cache.summary.autoBytes)) · \(store.cache.summary.autoCount) 首")
                        .font(.caption.monospacedDigit())
                        .foregroundStyle(YinqiTheme.secondary)
                }
            }
        }
        .padding(.vertical, 6)
    }
}

struct SettingsView: View {
    @Bindable var store: YinqiStore
    @State private var confirmSignOut = false
    @State private var showSongArtDefaults = false

    private var songArtDefaultsSummary: String {
        guard let s = store.songArtSettings else { return "画谁 · 画风 · 故事" }
        let styleText: String = {
            if s.style == "preset" {
                return SongArtStyleFamily.label(forKey: s.styleFixed, in: s.styleCatalog)
            }
            if s.style == "limited" || s.style == "rotate" {
                return s.stylePool.isEmpty ? "轮换" : "轮换 \(s.stylePool.count) 款"
            }
            return "按歌挑"
        }()
        let subjText = (SongArtSubjectMode(rawValue: s.subject) ?? .song).label
        return "\(subjText) · \(styleText)"
    }

    var body: some View {
        List {
            Section("外观与播放") {
                Picker("主题外观", selection: $store.appearance) {
                    ForEach(YinqiAppearance.allCases) { item in
                        Text(item.label).tag(item)
                    }
                }

                Toggle("音量均衡", isOn: Binding(
                    get: { store.player.replayGainEnabled },
                    set: { _ in store.toggleReplayGain() }
                ))
                .tint(YinqiTheme.toggleTrack)

                Toggle("无缝过渡", isOn: $store.autoMixEnabled)
                    .tint(YinqiTheme.toggleTrack)

                Toggle("自动续播", isOn: Binding(
                    get: { store.autoContinueEnabled },
                    set: { _ in store.toggleAutoContinue() }
                ))
                .tint(YinqiTheme.toggleTrack)

                Toggle("灵动岛歌词", isOn: $store.liveActivityEnabled)
                    .tint(YinqiTheme.toggleTrack)
            }
            .listRowBackground(YinqiTheme.surfaceElevated)

            Section("曲绘") {
                Button {
                    showSongArtDefaults = true
                } label: {
                    HStack {
                        Text("默认画图参数").foregroundStyle(YinqiTheme.primary)
                        Spacer()
                        Text(songArtDefaultsSummary)
                            .font(.subheadline)
                            .foregroundStyle(YinqiTheme.secondary)
                            .lineLimit(1)
                        Image(systemName: "chevron.right")
                            .font(.caption.weight(.semibold))
                            .foregroundStyle(YinqiTheme.tertiary)
                    }
                }
            }
            .listRowBackground(YinqiTheme.surfaceElevated)

            Section("曲库") {
                Button {
                    guard !store.isSyncingCatalog else { return }
                    guard store.library.signedIn else {
                        store.showToast("请先登录后再同步曲库")
                        return
                    }
                    guard store.player.network.isOnline else {
                        store.showToast("当前离线，无法同步曲库")
                        return
                    }
                    Task {
                        let ok = await store.refreshAllOnlineData(forceFreshRecs: true)
                        store.showToast(ok ? "曲库与推荐已同步（\(store.catalogCount) 首）" : "曲库同步失败，请稍后重试")
                    }
                } label: {
                    HStack {
                        Text("同步曲库").foregroundStyle(YinqiTheme.primary)
                        Spacer()
                        if store.isSyncingCatalog {
                            ProgressView().controlSize(.small)
                        } else {
                            Text("\(store.catalogCount) 首")
                                .font(.subheadline.monospacedDigit())
                                .foregroundStyle(YinqiTheme.secondary)
                        }
                    }
                }
                .disabled(store.isSyncingCatalog)

                Button {
                    store.router.push(.downloads)
                } label: {
                    HStack {
                        Text("已下载与缓存").foregroundStyle(YinqiTheme.primary)
                        Spacer()
                        Text(formatBytes(store.cache.summary.totalBytes))
                            .font(.subheadline.monospacedDigit())
                            .foregroundStyle(YinqiTheme.secondary)
                        Image(systemName: "chevron.right")
                            .font(.caption.weight(.semibold))
                            .foregroundStyle(YinqiTheme.tertiary)
                    }
                }

                #if DEBUG
                Button {
                    store.showsProbe = true
                } label: {
                    HStack {
                        Text("播放自动检查").foregroundStyle(YinqiTheme.primary)
                        Spacer()
                        Image(systemName: "waveform.path").foregroundStyle(YinqiTheme.secondary)
                    }
                }
                #endif
            }
            .listRowBackground(YinqiTheme.surfaceElevated)

            Section("账号") {
                HStack {
                    Text("网络状态").foregroundStyle(YinqiTheme.secondary)
                    Spacer()
                    Text(store.player.network.label).foregroundStyle(YinqiTheme.primary)
                }

                if store.library.needsReauth || !store.library.signedIn {
                    Button(store.library.isSigningIn ? "正在登录" : "使用通行密钥重新登录") {
                        Task { await store.reconnect() }
                    }
                    .disabled(store.library.isSigningIn)

                    if let failure = store.library.signInFailure {
                        Text(failure.message)
                            .font(.footnote)
                            .foregroundStyle(YinqiTheme.secondary)
                    }
                } else {
                    Button("退出登录", role: .destructive) {
                        confirmSignOut = true
                    }
                }
            }
            .listRowBackground(YinqiTheme.surfaceElevated)
        }
        .listStyle(.insetGrouped)
        .scrollContentBackground(.hidden)
        .background(YinqiTheme.canvas.ignoresSafeArea())
        .scrollEdgeEffectStyle(.soft, for: .top)
        .scrollEdgeEffectStyle(.soft, for: .bottom)
        .safeAreaPadding(.bottom, 100)
        .navigationTitle("设置")
        .task {
            await store.loadSongArtSettingsIfNeeded()
        }
        .sheet(isPresented: $showSongArtDefaults) {
            SongArtRulesSheet(store: store)
        }
        .confirmationDialog("确认退出登录？", isPresented: $confirmSignOut, titleVisibility: .visible) {
            Button("退出登录", role: .destructive) {
                store.library.signOut()
            }
            Button("取消", role: .cancel) {}
        }
    }
}

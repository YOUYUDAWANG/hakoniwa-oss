import SwiftUI

struct DiscoveryTrackList: View {
    let store: YinqiStore
    let tracks: [Song]
    let limit: Int
    var brought: [BroughtSong] = []
    var showsReasons = false
    var playSource: String? = nil
    @Binding var haptic: Int

    var body: some View {
        LazyVStack(spacing: 0) {
            ForEach(Array(tracks.prefix(limit).enumerated()), id: \.offset) { index, song in
                let recommendation = brought.indices.contains(index) ? brought[index] : nil
                SongRow(
                    song: song,
                    store: store,
                    minimumHeight: 58,
                    recommendation: recommendation,
                    showsRecommendationReason: showsReasons,
                    playSource: playSource
                ) {
                    haptic += 1
                    store.player.replaceQueue(tracks, at: index, playSource: playSource)
                }
                .onAppear {
                    if song.recBatch != nil {
                        store.reportRecPresented([song])
                    }
                }
                if index < min(limit, tracks.count) - 1 {
                    Rectangle().fill(YinqiTheme.hairline).frame(height: 0.5).padding(.leading, 58)
                }
            }
        }
    }
}

struct BroughtSongsView: View {
    let store: YinqiStore
    @State private var haptic = 0

    var body: some View {
        ScrollView {
            if let brought = store.broughtResponse, !brought.songs.isEmpty {
                DiscoveryTrackList(
                    store: store, tracks: brought.resolvedTracks(in: store.database),
                    limit: brought.songs.count, brought: brought.songs, showsReasons: true,
                    playSource: "nijika", haptic: $haptic
                )
                .padding(.horizontal, 20)
                .padding(.bottom, 128)
            } else {
                ContentUnavailableView("暂无推荐", systemImage: "music.note")
            }
        }
        .navigationTitle("跨平台推荐")
        .navigationBarTitleDisplayMode(.inline)
        .scrollEdgeEffectStyle(.soft, for: .top)
        .scrollEdgeEffectStyle(.soft, for: .bottom)
        .refreshable { await store.loadBroughtSongs() }
        .toolbar {
            if store.broughtResponse?.available == true {
                ToolbarItem(placement: .topBarTrailing) {
                    Button("更新推荐", systemImage: "arrow.clockwise") {
                        Task { await store.triggerBringMoreSongs() }
                    }
                    .labelStyle(.iconOnly)
                }
            }
        }
        .sensoryFeedback(.impact(weight: .light), trigger: haptic)
    }
}

struct MoodRadioSheet: View {
    let store: YinqiStore
    let onTuned: (String) -> Void
    @Environment(\.dismiss) private var dismiss
    @State private var prompt = ""
    @State private var errorMessage: String?

    private let moods = ["深夜静听", "日系女声", "轻快乐队", "温柔治愈", "提神醒脑"]

    var body: some View {
        NavigationStack {
            List {
                Section {
                    HStack {
                        TextField("想听什么？", text: $prompt, prompt: Text("想听什么？").foregroundStyle(YinqiTheme.secondary))
                            .submitLabel(.go)
                            .onSubmit { tune(prompt) }
                        if store.isTuningRadio {
                            ProgressView().controlSize(.small)
                        } else {
                            Button("调台", systemImage: "arrow.up.circle.fill") { tune(prompt) }
                                .labelStyle(.iconOnly)
                                .disabled(prompt.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                        }
                    }
                    .listRowBackground(Color.clear)
                    .listRowSeparatorTint(YinqiTheme.hairline)

                    if let errorMessage {
                        Text(errorMessage)
                            .font(.footnote)
                            .foregroundStyle(YinqiTheme.secondary)
                            .listRowBackground(Color.clear)
                            .listRowSeparator(.hidden)
                    }
                }

                if !store.radioStyles.isEmpty {
                    Section("电台探索倾向") {
                        Picker("探索倾向", selection: Binding(
                            get: { store.selectedRadioStyle },
                            set: { store.updateRecStyle($0) }
                        )) {
                            ForEach(store.radioStyles) { style in
                                Text(style.label).tag(style.id)
                            }
                        }
                        .pickerStyle(.segmented)
                        .labelsHidden()
                        .listRowBackground(Color.clear)
                        .listRowSeparator(.hidden)
                    }
                }

                Section("快捷心情") {
                    ForEach(moods, id: \.self) { mood in
                        Button {
                            tune(mood)
                        } label: {
                            HStack {
                                Text(mood)
                                    .foregroundStyle(YinqiTheme.primary)
                                Spacer()
                                Image(systemName: "sparkles")
                                    .font(.caption)
                                    .foregroundStyle(YinqiTheme.tertiary)
                            }
                            .contentShape(Rectangle())
                        }
                        .buttonStyle(.plain)
                        .listRowBackground(Color.clear)
                        .listRowSeparatorTint(YinqiTheme.hairline)
                    }
                }

                if !store.radioStations.isEmpty {
                    Section("主题电台") {
                        ForEach(store.radioStations) { station in
                            Button {
                                store.startRadio(stationID: station.id, title: station.title)
                                onTuned(station.title)
                                dismiss()
                            } label: {
                                HStack {
                                    VStack(alignment: .leading, spacing: 2) {
                                        Text(station.title)
                                            .font(.body.weight(.medium))
                                            .foregroundStyle(YinqiTheme.primary)
                                        if let tag = station.tag, !tag.isEmpty {
                                            Text(tag)
                                                .font(.caption)
                                                .foregroundStyle(YinqiTheme.secondary)
                                        }
                                    }
                                    Spacer()
                                    Image(systemName: "play.fill")
                                        .font(.caption.weight(.semibold))
                                        .foregroundStyle(YinqiTheme.secondary)
                                }
                                .contentShape(Rectangle())
                            }
                            .buttonStyle(.plain)
                            .listRowBackground(Color.clear)
                            .listRowSeparatorTint(YinqiTheme.hairline)
                        }
                    }
                }
            }
            .listStyle(.plain)
            .scrollContentBackground(.hidden)
            .background(YinqiTheme.canvas)
            .disabled(store.isTuningRadio)
            .navigationTitle("按心情听")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("关闭") { dismiss() }
                        .disabled(store.isTuningRadio)
                }
            }
        }
        .presentationDetents([.medium, .large])
        .presentationDragIndicator(.visible)
        .interactiveDismissDisabled(store.isTuningRadio)
    }

    private func tune(_ text: String) {
        let clean = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !clean.isEmpty, !store.isTuningRadio else { return }
        prompt = text
        errorMessage = nil
        Task {
            do {
                let tuned = try await store.tuneRadioByPrompt(clean)
                if tuned {
                    onTuned(clean)
                    dismiss()
                } else {
                    errorMessage = "没调出合适曲目，换个说法试试"
                }
            } catch {
                errorMessage = "调台失败，请重试"
            }
        }
    }
}

/// YouTube Music aggregated view + direct YouTube URL parse & lossless ingest bar.
struct YouTubeMusicSections: View {
    @Bindable var store: YinqiStore
    @Binding var haptic: Int

    var body: some View {
        VStack(alignment: .leading, spacing: 28) {
            if let ytm = store.ytmHome, ytm.requiresLogin?.isEmpty != false, !ytm.sections.isEmpty {
                ForEach(Array(ytm.sections.enumerated()), id: \.element.id) { idx, sec in
                    if !sec.tracks.isEmpty {
                        VStack(alignment: .leading, spacing: 10) {
                            HStack {
                                Text(sec.title.isEmpty ? "YouTube Music 推荐" : sec.title)
                                    .font(.system(size: 20, weight: .bold))
                                    .tracking(-0.3)
                                    .foregroundStyle(YinqiTheme.primary)
                                Spacer()
                                if idx == 0 {
                                    Button {
                                        haptic += 1
                                        Task { await store.loadYTMHome(force: true) }
                                    } label: {
                                        HStack(spacing: 4) {
                                            Image(systemName: "arrow.clockwise")
                                                .font(.system(size: 10.5, weight: .bold))
                                            Text(store.isLoadingYTMHome ? "刷新中" : "换一批")
                                                .font(.footnote.weight(.semibold))
                                        }
                                        .foregroundStyle(YinqiTheme.secondary)
                                        .padding(.vertical, 6)
                                    }
                                    .buttonStyle(.plain)
                                    .disabled(store.isLoadingYTMHome)
                                }
                            }
                            DiscoveryTrackList(store: store, tracks: sec.tracks, limit: sec.tracks.count, playSource: "online", haptic: $haptic)
                        }
                        .padding(.horizontal, 20)
                    }
                    if !sec.items.isEmpty {
                        VStack(alignment: .leading, spacing: 10) {
                            HStack {
                                Text(sec.title.isEmpty ? "推荐合集" : sec.title)
                                    .font(.system(size: 20, weight: .bold))
                                    .tracking(-0.3)
                                    .foregroundStyle(YinqiTheme.primary)
                                Spacer()
                                if idx == 0 && sec.tracks.isEmpty {
                                    Button {
                                        haptic += 1
                                        Task { await store.loadYTMHome(force: true) }
                                    } label: {
                                        HStack(spacing: 4) {
                                            Image(systemName: "arrow.clockwise")
                                                .font(.system(size: 10.5, weight: .bold))
                                            Text(store.isLoadingYTMHome ? "刷新中" : "换一批")
                                                .font(.footnote.weight(.semibold))
                                        }
                                        .foregroundStyle(YinqiTheme.secondary)
                                        .padding(.vertical, 6)
                                    }
                                    .buttonStyle(.plain)
                                    .disabled(store.isLoadingYTMHome)
                                }
                            }
                            .padding(.horizontal, 20)
                            ScrollView(.horizontal) {
                                LazyHStack(alignment: .top, spacing: 14) {
                                    ForEach(sec.items.prefix(10)) { card in
                                        Button {
                                            haptic += 1
                                            switch (card.type ?? "playlist").lowercased() {
                                            case "album":
                                                store.router.push(.onlineCollection(kind: "ytm-album", id: card.id, title: card.title, provider: "youtube"))
                                            case "artist":
                                                store.router.push(.onlineArtist(provider: "youtube", id: card.id, name: card.title))
                                            default:
                                                store.router.push(.onlineCollection(kind: "ytm-playlist", id: card.id, title: card.title, provider: "youtube"))
                                            }
                                        } label: {
                                            VStack(alignment: .leading, spacing: 6) {
                                                CoverView(coverID: card.coverArt, pipeline: store.library.imagePipeline,
                                                          http: store.library.http, size: 152, cornerRadius: 12, requestPixelSize: 360)
                                                    .shadow(color: YinqiTheme.coverShadow, radius: 8, y: 4)
                                                Text(card.title)
                                                    .font(.system(size: 14, weight: .medium))
                                                    .foregroundStyle(YinqiTheme.primary)
                                                    .lineLimit(2)
                                            }
                                            .frame(width: 152, alignment: .leading)
                                        }
                                        .buttonStyle(.plain)
                                    }
                                }
                                .padding(.horizontal, 20)
                            }
                            .scrollIndicators(.hidden)
                        }
                    }
                }
            } else if store.isLoadingYTMHome {
                ProgressView()
                    .frame(maxWidth: .infinity)
                    .padding(.top, 24)
            } else {
                HStack {
                    Text(store.ytmHome?.requiresLogin?.isEmpty == false ? "需要在箱庭网页端连接 YouTube Music" : "YouTube Music 暂不可用")
                        .font(.subheadline)
                        .foregroundStyle(YinqiTheme.secondary)
                    Spacer()
                    Button("重试") { Task { await store.loadYTMHome(force: true) } }
                        .font(.subheadline.weight(.semibold))
                }
                .padding(.horizontal, 20)
            }
        }
        .task { await store.loadYTMHome() }
    }
}

/// Shown in Search when the query is a YouTube link: resolve it, then send it to the library.
struct YouTubeLinkIngestRow: View {
    let url: String
    @Bindable var store: YinqiStore

    @State private var isPlanning = false
    @State private var plan: YouTubePlanResponse?
    @State private var submitted = false
    @State private var plannedURL = ""

    static func isYouTubeLink(_ text: String) -> Bool {
        let t = text.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        return t.hasPrefix("http") && (t.contains("youtube.com/") || t.contains("youtu.be/"))
    }

    var body: some View {
        HStack(spacing: 12) {
            Image(systemName: "link")
                .font(.subheadline.weight(.semibold))
                .foregroundStyle(YinqiTheme.secondary)
                .frame(width: 44, height: 44)
                .background(YinqiTheme.surfaceSubtle, in: .rect(cornerRadius: 8, style: .continuous))
            VStack(alignment: .leading, spacing: 2) {
                Text(plan?.resolvedTitle ?? "YouTube 链接")
                    .font(.subheadline.weight(.semibold))
                    .foregroundStyle(YinqiTheme.primary)
                    .lineLimit(1)
                if let plan {
                    Text(plan.isAlreadyInLibrary ? "已在曲库" : (plan.resolvedArtist ?? "YouTube"))
                        .font(.caption)
                        .foregroundStyle(YinqiTheme.secondary)
                        .lineLimit(1)
                }
            }
            Spacer(minLength: 8)
            if isPlanning {
                ProgressView().controlSize(.small)
            } else if submitted {
                Text("已提交")
                    .font(.caption.weight(.semibold))
                    .foregroundStyle(YinqiTheme.secondary)
            } else {
                Button(plan == nil ? "解析" : (plan!.isAlreadyInLibrary ? "重新入库" : "入库")) {
                    if plan == nil { parse() } else { submit() }
                }
                .font(.caption.weight(.semibold))
                .foregroundStyle(YinqiTheme.primaryButtonFg)
                .padding(.horizontal, 14)
                .padding(.vertical, 7)
                .background(YinqiTheme.primaryButtonBg, in: .capsule)
                .buttonStyle(.plain)
            }
        }
        .task(id: cleanURL) {
            if plannedURL != cleanURL {
                plan = nil
                submitted = false
                plannedURL = cleanURL
            }
            guard plan == nil, !submitted, !cleanURL.isEmpty,
                  store.library.signedIn, store.player.network.isOnline, !store.isDemoMode else { return }
            try? await Task.sleep(for: .milliseconds(350))
            guard !Task.isCancelled else { return }
            await parseAsync(silent: true)
        }
    }

    private var cleanURL: String { url.trimmingCharacters(in: .whitespacesAndNewlines) }

    private func parse() {
        Task { await parseAsync(silent: false) }
    }

    private func parseAsync(silent: Bool) async {
        guard !isPlanning else { return }
        let targetURL = cleanURL
        isPlanning = true
        defer { isPlanning = false }
        if let p = try? await store.library.youtubePlan(url: targetURL) {
            guard !Task.isCancelled, cleanURL == targetURL else { return }
            plan = p
        } else if !silent {
            store.showToast("链接解析失败")
        }
    }

    private func submit() {
        guard let plan else { return }
        let title = plan.resolvedTitle ?? ""
        let artist = plan.resolvedArtist ?? ""
        Task {
            if let res = try? await store.library.ingestYouTube(
                url: cleanURL, title: title, artist: artist, force: plan.isAlreadyInLibrary
            ), res.ok != false {
                submitted = true
                store.showToast("已提交入库", undoTitle: "查看进度") {
                    store.isPlayerPopupOpen = false
                    store.router.push(.ingestQueue)
                }
            } else {
                store.showToast("入库提交失败")
            }
        }
    }
}

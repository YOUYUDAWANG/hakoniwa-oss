import SwiftUI

struct LyricsScrollView: View {
    @Bindable var store: YinqiStore
    let onOpenCandidates: () -> Void
    var onBrowsingChanged: (Bool) -> Void = { _ in }

    private var items: [LyricDisplayItem] { store.currentLyricItems }

    var body: some View {
        Group {
            if store.isLoadingLyrics && items.isEmpty {
                ProgressView()
                    .tint(.white)
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
            } else if items.isEmpty {
                emptyState
            } else {
                LyricsStage(
                    store: store,
                    ink: .warmWhite,
                    onBrowsingChanged: onBrowsingChanged
                )
                .id(store.currentLyricsSongID)
            }
        }
    }

    private var emptyState: some View {
        VStack(spacing: 14) {
            Text(store.currentLyrics?.isHidden == true
                 ? "纯音乐"
                 : (store.currentLyrics?.isChecking == true ? "正在匹配歌词…" : "暂无歌词"))
                .font(.body)
                .foregroundStyle(.white.opacity(0.65))
            if let song = store.player.current {
                HStack(spacing: 10) {
                    Button("查找歌词", action: onOpenCandidates)
                        .font(.subheadline.weight(.medium))
                        .foregroundStyle(.white)
                        .padding(.horizontal, 16)
                        .padding(.vertical, 9)
                        .background(.white.opacity(0.14), in: .capsule)
                    Button("重新匹配") {
                        store.loadLyrics(for: song, force: true)
                    }
                    .font(.subheadline.weight(.medium))
                    .foregroundStyle(.white.opacity(0.85))
                    .padding(.horizontal, 14)
                    .padding(.vertical, 9)
                    .background(.white.opacity(0.08), in: .capsule)
                }
            }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
    }
}

struct LyricCandidatesSheet: View {
    let song: Song
    @Bindable var store: YinqiStore
    @Environment(\.dismiss) private var dismiss

    @State private var titleQuery = ""
    @State private var artistQuery = ""
    @State private var candidates: [LyricCandidate] = []
    @State private var isLoading = false
    @State private var isCheckingVerdicts = false
    @State private var checkResult: LyricCandidateCheckResponse?
    @State private var errorMessage: String?

    private var orderedCandidates: [LyricCandidate] {
        guard let pick = checkResult?.pick, !pick.isEmpty else { return candidates }
        return candidates.sorted { lhs, rhs in
            let lCur = lhs.current == true
            let rCur = rhs.current == true
            if lCur != rCur { return lCur }
            let lPick = lhs.id == pick
            let rPick = rhs.id == pick
            if lPick != rPick { return lPick }
            let lBad = checkResult?.verdicts[lhs.id]?.isMismatch == true
            let rBad = checkResult?.verdicts[rhs.id]?.isMismatch == true
            if lBad != rBad { return !lBad }
            return false
        }
    }

    var body: some View {
        let isHidden = store.currentLyricsSongID == song.id && store.currentLyrics?.isHidden == true
        NavigationStack {
            List {
                Section {
                    TextField("歌名", text: $titleQuery)
                        .listRowBackground(Color.clear)
                    TextField("歌手", text: $artistQuery)
                        .listRowBackground(Color.clear)
                    Button("搜索") { Task { await fetch() } }
                        .disabled(isLoading)
                        .listRowBackground(Color.clear)
                    Button("自动重新匹配") {
                        store.loadLyrics(for: song, force: true)
                        dismiss()
                    }
                    .listRowBackground(Color.clear)
                    Button(isHidden ? "恢复歌词显示" : "标为纯音乐（隐藏歌词）") {
                        store.setLyricsHidden(for: song, hidden: !isHidden)
                        dismiss()
                    }
                    .foregroundStyle(YinqiTheme.secondary)
                    .listRowBackground(Color.clear)
                }

                if isLoading {
                    ProgressView()
                        .frame(maxWidth: .infinity)
                        .listRowBackground(Color.clear)
                } else if let errorMessage {
                    Text(errorMessage)
                        .font(.footnote)
                        .foregroundStyle(YinqiTheme.secondary)
                        .listRowBackground(Color.clear)
                } else if !candidates.isEmpty {
                    Section {
                        if let note = checkResult?.note, !note.isEmpty {
                            Text(note)
                                .font(.caption)
                                .foregroundStyle(YinqiTheme.secondary)
                                .listRowBackground(Color.clear)
                                .listRowSeparator(.hidden)
                        }
                        ForEach(orderedCandidates) { cand in
                            let isPicked = checkResult?.pick == cand.id
                            let verdict = checkResult?.verdicts[cand.id]
                            let isMismatch = verdict?.isMismatch == true
                            Button {
                                Task {
                                    if await store.chooseLyricsCandidate(songID: song.id, candidateID: cand.id) {
                                        dismiss()
                                    }
                                }
                            } label: {
                                VStack(alignment: .leading, spacing: 5) {
                                    HStack(spacing: 6) {
                                        let displayTitle = (cand.title?.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty == false)
                                            ? cand.title!
                                            : song.title
                                        Text(displayTitle)
                                            .font(.subheadline.weight(.semibold))
                                            .foregroundStyle(YinqiTheme.primary)
                                        if cand.current == true {
                                            Text("正在用")
                                                .font(.caption2.weight(.semibold))
                                                .foregroundStyle(YinqiTheme.secondary)
                                        }
                                        if isPicked {
                                            Text("AI 推荐")
                                                .font(.caption2.weight(.semibold))
                                                .foregroundStyle(YinqiTheme.amber)
                                        } else if let v = verdict, !v.name.isEmpty, isMismatch {
                                            Text(v.name)
                                                .font(.caption2)
                                                .foregroundStyle(YinqiTheme.tertiary)
                                        }
                                        Spacer()
                                        Text(cand.sourceLabel)
                                            .font(.caption2)
                                            .foregroundStyle(YinqiTheme.secondary)
                                    }
                                    HStack(spacing: 8) {
                                        if let artist = cand.artist, !artist.isEmpty {
                                            Text(artist).font(.caption).foregroundStyle(YinqiTheme.secondary)
                                        }
                                        if cand.synced == true {
                                            Text("有时间轴").font(.caption2).foregroundStyle(YinqiTheme.secondary)
                                        }
                                        if cand.hasTranslation == true {
                                            Text("含译文").font(.caption2).foregroundStyle(YinqiTheme.secondary)
                                        }
                                    }
                                    if let why = verdict?.why, !why.isEmpty {
                                        Text(why)
                                            .font(.caption)
                                            .foregroundStyle(isPicked ? YinqiTheme.primary.opacity(0.78) : YinqiTheme.secondary)
                                            .lineLimit(2)
                                    }
                                    if let preview = cand.preview, !preview.isEmpty {
                                        Text(preview.prefix(2).joined(separator: " / "))
                                            .font(.caption)
                                            .foregroundStyle(YinqiTheme.tertiary)
                                            .lineLimit(2)
                                    }
                                }
                                .opacity(isMismatch && cand.current != true ? 0.52 : 1.0)
                                .padding(.vertical, 4)
                            }
                            .buttonStyle(.plain)
                            .listRowBackground(Color.clear)
                            .listRowSeparatorTint(YinqiTheme.hairline)
                        }
                    } header: {
                        HStack(spacing: 6) {
                            Text("候选")
                            if isCheckingVerdicts {
                                ProgressView().controlSize(.mini)
                                Text("核对中")
                                    .font(.caption2)
                                    .foregroundStyle(YinqiTheme.tertiary)
                            }
                        }
                    }
                }
            }
            .listStyle(.plain)
            .scrollContentBackground(.hidden)
            .background(YinqiTheme.canvas)
            .navigationTitle("更换歌词")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .topBarTrailing) {
                    Button("关闭") { dismiss() }
                }
            }
        }
        .task(id: song.id) {
            titleQuery = song.title
            artistQuery = song.artist
            await fetch()
        }
    }

    private func fetch() async {
        isLoading = true
        errorMessage = nil
        checkResult = nil
        do {
            candidates = try await store.library.lyricCandidates(song.id, title: titleQuery, artist: artistQuery)
            isLoading = false
            if candidates.isEmpty {
                errorMessage = "没有找到匹配的候选歌词"
                return
            }
            await runCandidateCheck()
        } catch {
            isLoading = false
            errorMessage = "查找失败，请检查网络"
        }
    }

    private func runCandidateCheck() async {
        guard !store.isDemoMode, store.library.signedIn, store.player.network.isOnline, !candidates.isEmpty else { return }
        isCheckingVerdicts = true
        defer { isCheckingVerdicts = false }
        let customTitle = titleQuery.trimmingCharacters(in: .whitespacesAndNewlines) == song.title ? "" : titleQuery
        let customArtist = artistQuery.trimmingCharacters(in: .whitespacesAndNewlines) == song.artist ? "" : artistQuery
        if let res = try? await store.library.checkLyricCandidates(song.id, title: customTitle, artist: customArtist),
           !Task.isCancelled, res.checked {
            checkResult = res
        }
    }
}

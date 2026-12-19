import SwiftUI

/// Picker sheet invoked from any song menu ("加入歌单") with inline quick-create.
struct AddToPlaylistSheet: View {
    let song: Song
    @Bindable var store: YinqiStore
    @Environment(\.dismiss) private var dismiss

    @State private var showCreateAlert = false
    @State private var newName = ""
    private enum Submission: Equatable {
        case create
        case existing(String)
    }

    @State private var submission: Submission?
    @State private var errorMessage: String?
    @State private var successMessage: String?
    @State private var existingPlaylistIDs: Set<String> = []

    var body: some View {
        NavigationStack {
            List {
                if let errorMessage {
                    Text(errorMessage)
                        .font(.footnote)
                        .foregroundStyle(YinqiTheme.secondary)
                        .listRowBackground(Color.clear)
                }
                if song.isOnline {
                    Text("在线曲目将自动提交入库，完成后加入所选歌单")
                        .font(.footnote)
                        .foregroundStyle(YinqiTheme.secondary)
                        .listRowBackground(Color.clear)
                        .listRowSeparator(.hidden)
                }
                Button {
                    newName = ""
                    showCreateAlert = true
                } label: {
                    HStack(spacing: 12) {
                        Image(systemName: "plus")
                            .font(.system(size: 18, weight: .semibold))
                            .foregroundStyle(YinqiTheme.primary)
                            .frame(width: 46, height: 46)
                            .background(YinqiTheme.buttonSoft, in: .rect(cornerRadius: 10, style: .continuous))
                        Text(song.isOnline ? "新建歌单并入库加入" : "新建歌单并加入")
                            .font(.body.weight(.medium))
                            .foregroundStyle(YinqiTheme.primary)
                        Spacer()
                        if submission == .create { ProgressView().controlSize(.small) }
                    }
                    .padding(.vertical, 4)
                    .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .listRowBackground(Color.clear)
                .listRowSeparatorTint(YinqiTheme.hairline)

                ForEach(store.allPlaylists) { playlist in
                    let firstCover = store.playlistCovers[playlist.id] ?? playlist.coverArt
                    let alreadyIn = existingPlaylistIDs.contains(playlist.id)
                    Button {
                        submitExisting(playlist)
                    } label: {
                        HStack(spacing: 12) {
                            CoverView(
                                coverID: firstCover,
                                pipeline: store.library.imagePipeline,
                                http: store.library.http,
                                size: 46,
                                cornerRadius: 8,
                                requestPixelSize: 160
                            )
                            VStack(alignment: .leading, spacing: 2) {
                                Text(playlist.name)
                                    .font(.body.weight(.medium))
                                    .foregroundStyle(YinqiTheme.primary)
                                    .lineLimit(1)
                                if let count = playlist.songCount {
                                    Text("\(count) 首")
                                        .font(.caption.monospacedDigit())
                                        .foregroundStyle(YinqiTheme.secondary)
                                }
                            }
                            Spacer()
                            if submission == .existing(playlist.id) {
                                ProgressView().controlSize(.small)
                            } else if alreadyIn {
                                HStack(spacing: 4) {
                                    Image(systemName: "checkmark")
                                    Text("已在歌单")
                                }
                                .font(.caption.weight(.medium))
                                .foregroundStyle(YinqiTheme.secondary)
                            }
                        }
                        .padding(.vertical, 3)
                        .contentShape(Rectangle())
                    }
                    .buttonStyle(.plain)
                    .listRowBackground(Color.clear)
                    .listRowSeparatorTint(YinqiTheme.hairline)
                }
            }
            .disabled(submission != nil)
            .listStyle(.plain)
            .scrollContentBackground(.hidden)
            .background(YinqiTheme.canvas)
            .navigationTitle("加入歌单")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .topBarTrailing) {
                    Button("关闭") { dismiss() }
                        .disabled(submission != nil)
                }
            }
            .alert("新建歌单", isPresented: $showCreateAlert) {
                TextField("歌单名称", text: $newName)
                Button("取消", role: .cancel) {}
                Button("创建") {
                    let name = newName.trimmingCharacters(in: .whitespacesAndNewlines)
                    let msg = song.isOnline
                        ? "已新建「\(name)」，入库完成后自动加入"
                        : "已新建「\(name)」并加入歌曲"
                    submit(.create, success: msg) {
                        await store.createPlaylist(name: name, songs: [song], showsFeedback: false)
                    }
                }
                .disabled(newName.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
            }
            .task(id: song.id) {
                if !song.isOnline {
                    existingPlaylistIDs = store.database.playlistIDs(containing: song.id)
                }
            }
        }
        .presentationDetents([.medium, .large])
        .presentationDragIndicator(.visible)
        .interactiveDismissDisabled(submission != nil)
        .tint(YinqiTheme.primary)
        .onDisappear {
            if let successMessage { store.showToast(successMessage) }
        }
    }

    private func submitExisting(_ playlist: Playlist) {
        submission = .existing(playlist.id)
        errorMessage = nil
        if !song.isOnline && existingPlaylistIDs.contains(playlist.id) {
            Task {
                let entries = store.database.playlistEntries(playlist.id)
                if let entry = entries.last(where: { $0.song.id == song.id }) {
                    let removed = await store.removeSong(song, atIndex: entry.position, fromPlaylistID: playlist.id)
                    if removed {
                        existingPlaylistIDs.remove(playlist.id)
                        successMessage = "已从「\(playlist.name)」移出"
                        dismiss()
                    } else {
                        errorMessage = "移出歌单失败，请稍后重试"
                    }
                } else {
                    existingPlaylistIDs.remove(playlist.id)
                    errorMessage = "该歌曲已不在歌单中"
                }
                submission = nil
            }
            return
        }
        Task {
            switch await store.addSongToPlaylistWithFeedback(song, playlist: playlist) {
            case .added:
                existingPlaylistIDs.insert(playlist.id)
                successMessage = "已加入「\(playlist.name)」"
                dismiss()
            case .queuedIngest:
                successMessage = "已提交入库，完成后将自动加入「\(playlist.name)」"
                dismiss()
            case .failed(let msg):
                errorMessage = msg
            }
            submission = nil
        }
    }

    private func submit(_ target: Submission, success: String, action: @escaping () async -> Bool) {
        submission = target
        errorMessage = nil
        Task {
            if await action() {
                successMessage = success
                dismiss()
            } else {
                errorMessage = target == .create ? "创建歌单失败，请重试" : "加入歌单失败，请重试"
            }
            submission = nil
        }
    }
}

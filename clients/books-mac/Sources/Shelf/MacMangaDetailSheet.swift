import SwiftUI

/// 在线漫画作品详情与分话缓存抽屉（对齐 iOS `MangaSeriesDetailSheet`）。
struct MacMangaDetailSheet: View {
    @Environment(ShuxiModel.self) private var life
    @Environment(\.dismiss) private var dismiss

    let comic: MangaTitle
    let onOpenReader: (MangaTitle, MangaChapter?, Bool) -> Void

    @State private var cover: ShuxiImage?
    @State private var info: MangaDetailInfo?
    @State private var chapters: [MangaChapter] = []
    @State private var loading = true
    @State private var errorText: String?
    @State private var reversedOrder = false

    private var store: MangaNativeStore { life.books.mangaStore }
    private var liveComic: MangaTitle { store.shelfById[comic.id] ?? comic }
    private var isPinned: Bool { liveComic.pinned == true }

    private var displayChapters: [MangaChapter] {
        reversedOrder ? chapters.reversed() : chapters
    }

    private var resumeChapter: MangaChapter? {
        if let p = liveComic.progress, let hit = chapters.first(where: { $0.id == p.chapter.id }) {
            return hit
        }
        return chapters.first { !$0.locked } ?? chapters.first
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            HStack(alignment: .top, spacing: 20) {
                ZStack(alignment: .topLeading) {
                    if let cover {
                        Image(nsImage: cover)
                            .resizable()
                            .scaledToFill()
                    } else {
                        let tone = MacShuxiTheme.spineTones[abs(comic.id) % MacShuxiTheme.spineTones.count]
                        tone
                        Text(comic.title)
                            .font(.system(size: 13, weight: .semibold, design: .serif))
                            .foregroundStyle(.white.opacity(0.92))
                            .lineLimit(4)
                            .padding(10)
                    }
                }
                .frame(width: 108, height: 162)
                .clipShape(RoundedRectangle(cornerRadius: 8, style: .continuous))
                .overlay {
                    RoundedRectangle(cornerRadius: 8, style: .continuous)
                        .strokeBorder(MacShuxiTheme.hairline, lineWidth: 0.6)
                }
                .shadow(color: .black.opacity(0.14), radius: 8, x: 0, y: 3)

                VStack(alignment: .leading, spacing: 8) {
                    HStack(alignment: .top) {
                        Text(comic.title)
                            .font(.system(size: 20, weight: .semibold))
                            .foregroundStyle(MacShuxiTheme.label)
                            .lineLimit(2)
                        Spacer()
                        Button("关闭") { dismiss() }
                            .keyboardShortcut(.cancelAction)
                    }

                    if let info {
                        let meta = [info.author ?? "", info.statusLabel].filter { !$0.isEmpty }.joined(separator: " · ")
                        if !meta.isEmpty {
                            Text(meta)
                                .font(.system(size: 12.5))
                                .foregroundStyle(MacShuxiTheme.labelSecondary)
                        }
                        if let desc = info.description, !desc.isEmpty {
                            Text(desc)
                                .font(.system(size: 12.5))
                                .foregroundStyle(MacShuxiTheme.labelSecondary)
                                .lineLimit(4)
                                .lineSpacing(3)
                        }
                    }

                    Spacer(minLength: 4)

                    HStack(spacing: 10) {
                        Button {
                            let target = resumeChapter
                            dismiss()
                            onOpenReader(liveComic, target, true)
                        } label: {
                            HStack(spacing: 6) {
                                Image(systemName: "book.pages")
                                    .font(.system(size: 12, weight: .semibold))
                                Text(liveComic.progress != nil ? "继续阅读 · \(liveComic.progress?.chapter.title ?? "")" : "开始阅读")
                                    .font(.system(size: 13, weight: .semibold))
                                    .lineLimit(1)
                            }
                            .foregroundStyle(MacShuxiTheme.primaryButtonFg)
                            .padding(.horizontal, 16)
                            .frame(height: 32)
                            .background(MacShuxiTheme.primaryButtonBg, in: Capsule())
                        }
                        .buttonStyle(MacShuxiPressStyle())
                        .disabled(chapters.isEmpty && loading)

                        Button {
                            store.togglePin(book: liveComic, client: life.client)
                            life.refreshMangaShelfFromLocalStore()
                        } label: {
                            Label(isPinned ? "已在书架" : "固定到书架", systemImage: isPinned ? "star.fill" : "star")
                                .font(.system(size: 12.5, weight: .medium))
                                .foregroundStyle(isPinned ? MacShuxiTheme.accentAdaptive : MacShuxiTheme.label)
                                .padding(.horizontal, 12)
                                .frame(height: 32)
                                .background(MacShuxiTheme.surfaceSubtle, in: Capsule())
                        }
                        .buttonStyle(MacShuxiPressStyle())

                        if let client = life.client, !chapters.isEmpty {
                            Button {
                                batchCacheNextFive(client: client)
                            } label: {
                                Label("缓存后续 5 话", systemImage: "arrow.down.circle")
                                    .font(.system(size: 12, weight: .medium))
                                    .foregroundStyle(MacShuxiTheme.labelSecondary)
                                    .padding(.horizontal, 11)
                                    .frame(height: 32)
                                    .background(MacShuxiTheme.surfaceSubtle, in: Capsule())
                            }
                            .buttonStyle(MacShuxiPressStyle())
                        }
                    }
                }
            }
            .padding(22)

            Rectangle().fill(MacShuxiTheme.hairline).frame(height: 0.5)

            HStack {
                Text("全部章节（\(chapters.count) 话）")
                    .font(.system(size: 13, weight: .semibold).monospacedDigit())
                    .foregroundStyle(MacShuxiTheme.label)
                let cachedCount = store.downloadedChapters(for: comic.id).count
                if cachedCount > 0 {
                    Text("· 已离线 \(cachedCount) 话")
                        .font(.system(size: 12).monospacedDigit())
                        .foregroundStyle(MacShuxiTheme.accentAdaptive)
                }
                Spacer()
                Button {
                    reversedOrder.toggle()
                } label: {
                    Label(reversedOrder ? "倒序" : "正序", systemImage: "arrow.up.arrow.down")
                        .font(.system(size: 12))
                        .foregroundStyle(MacShuxiTheme.labelSecondary)
                }
                .buttonStyle(.plain)
            }
            .padding(.horizontal, 22)
            .padding(.vertical, 10)

            Rectangle().fill(MacShuxiTheme.hairline).frame(height: 0.5)

            if loading && chapters.isEmpty {
                HStack(spacing: 10) {
                    ProgressView().controlSize(.small)
                    Text("正在拉取章节列表…")
                        .font(.system(size: 13))
                        .foregroundStyle(MacShuxiTheme.labelSecondary)
                }
                .frame(maxWidth: .infinity, maxHeight: .infinity)
            } else if let errorText, chapters.isEmpty {
                VStack(spacing: 10) {
                    Text(errorText)
                        .font(.system(size: 13))
                        .foregroundStyle(MacShuxiTheme.labelSecondary)
                    Button("重试") { Task { await load() } }
                }
                .frame(maxWidth: .infinity, maxHeight: .infinity)
            } else {
                ScrollView {
                    LazyVStack(alignment: .leading, spacing: 0) {
                        ForEach(Array(displayChapters.enumerated()), id: \.element.id) { idx, ch in
                            if idx > 0 { Rectangle().fill(MacShuxiTheme.hairline).frame(height: 0.5) }
                            chapterRow(ch)
                        }
                    }
                    .padding(.horizontal, 22)
                    .padding(.bottom, 18)
                }
            }
        }
        .frame(width: 640, height: 600)
        .background(MacShuxiTheme.canvas)
        .task { await load() }
    }

    private func chapterRow(_ ch: MangaChapter) -> some View {
        let key = "\(comic.id)/\(ch.id)"
        let isCurrent = liveComic.progress?.chapter.id == ch.id
        let isDownloaded = store.isChapterDownloaded(bookId: comic.id, chapterId: ch.id)
        let isDownloading = store.activeDownloads.contains(key)
        let rec = store.downloads[key]

        return HStack(spacing: 12) {
            Button {
                guard !ch.locked else { return }
                dismiss()
                let isSame = liveComic.progress?.chapter.id == ch.id
                onOpenReader(liveComic, ch, isSame)
            } label: {
                HStack(spacing: 8) {
                    if isCurrent {
                        Circle().fill(MacShuxiTheme.accentAdaptive).frame(width: 6, height: 6)
                    }
                    Text(ch.title)
                        .font(.system(size: 13.5, weight: isCurrent ? .semibold : .regular))
                        .foregroundStyle(ch.locked ? MacShuxiTheme.labelTertiary : (isCurrent ? MacShuxiTheme.accentAdaptive : MacShuxiTheme.label))
                        .lineLimit(1)
                    if ch.locked {
                        Image(systemName: "lock.fill")
                            .font(.system(size: 10))
                            .foregroundStyle(MacShuxiTheme.labelTertiary)
                    }
                }
                .frame(maxWidth: .infinity, alignment: .leading)
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .disabled(ch.locked)

            if isDownloaded {
                HStack(spacing: 8) {
                    Text("已离线")
                        .font(.system(size: 11, weight: .medium))
                        .foregroundStyle(MacShuxiTheme.labelTertiary)
                    Button {
                        store.deleteDownload(bookId: comic.id, chapterId: ch.id)
                    } label: {
                        Image(systemName: "trash")
                            .font(.system(size: 11.5))
                            .foregroundStyle(MacShuxiTheme.labelTertiary)
                    }
                    .buttonStyle(.plain)
                    .help("删除本话离线缓存")
                }
            } else if isDownloading, let rec {
                Text("\(rec.savedPages)/\(max(1, rec.totalPages)) 页")
                    .font(.system(size: 11, design: .monospaced))
                    .foregroundStyle(MacShuxiTheme.accentAdaptive)
            } else if !ch.locked, let client = life.client {
                Button {
                    store.startDownload(book: liveComic, chapter: ch, client: client)
                } label: {
                    Image(systemName: "arrow.down.circle")
                        .font(.system(size: 14))
                        .foregroundStyle(MacShuxiTheme.labelSecondary)
                }
                .buttonStyle(.plain)
                .help("离线缓存这一话")
            }
        }
        .padding(.vertical, 10)
    }

    private func load() async {
        let local = store.downloadedChapters(for: comic.id).map(\.chapter).sorted { $0.id < $1.id }
        if chapters.isEmpty { chapters = local }
        guard let client = life.client else {
            loading = false
            if local.isEmpty {
                errorText = "连接箱庭后即可查看在线漫画详情与分话"
            } else {
                errorText = "当前离线，仅显示本机已下载的 \(local.count) 话"
            }
            return
        }
        loading = true
        errorText = nil
        defer { loading = false }

        async let covTask = store.loadCoverImage(client: client, bookId: comic.id)
        async let infoTask = try? store.fetchInfo(client: client, bookId: comic.id)
        async let chTask = try? store.fetchChapters(client: client, bookId: comic.id)

        cover = await covTask
        info = await infoTask
        if let list = await chTask, !list.isEmpty {
            chapters = list
        } else if !local.isEmpty {
            chapters = local
            errorText = "当前离线，仅显示本机已下载的 \(local.count) 话"
        } else {
            errorText = "暂时没能拉取章节列表，请稍后重试"
        }
    }

    private func batchCacheNextFive(client: LifeClient) {
        let startIdx: Int
        if let cur = resumeChapter, let idx = chapters.firstIndex(where: { $0.id == cur.id }) {
            startIdx = idx
        } else {
            startIdx = 0
        }
        let targets = chapters[startIdx...].filter { !$0.locked && !store.isChapterDownloaded(bookId: comic.id, chapterId: $0.id) }.prefix(5)
        for ch in targets {
            store.startDownload(book: liveComic, chapter: ch, client: client, silent: true)
        }
        life.showNotice(targets.isEmpty ? "后续章节已在离线缓存中" : "已开始缓存 \(targets.count) 话")
    }
}

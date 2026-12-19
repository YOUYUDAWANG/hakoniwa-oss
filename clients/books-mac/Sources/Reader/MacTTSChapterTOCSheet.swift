import PDFKit
import SwiftUI

/// 广播剧台本专用章节目录（对齐 iOS `ShuxiHeadlessTOCSheet`：支持跳章同步切换朗读，并保留台本界面）。
struct MacTTSChapterTOCSheet: View {
    @Environment(ShuxiModel.self) private var life
    @Environment(\.dismiss) private var dismiss
    @Bindable var player: BookTTSPlayer

    @State private var entries: [BookEpubStreamArchive.EpubTOCItem] = []
    @State private var loading = false
    @State private var downloading = false
    @State private var isFromCache = false

    static func highlightedIndex(_ indices: [Int], chapter: Int) -> Int {
        indices.filter { $0 <= chapter }.max() ?? chapter
    }

    var body: some View {
        let highlighted = Self.highlightedIndex(entries.map(\.chapterIndex), chapter: player.activeChapterIndex)

        VStack(alignment: .leading, spacing: 0) {
            HStack {
                Text("章节目录")
                    .font(.system(size: 18, weight: .semibold))
                    .foregroundStyle(.white)
                Spacer()
                Button("关闭") { dismiss() }
                    .keyboardShortcut(.cancelAction)
            }
            .padding(.horizontal, 22)
            .padding(.top, 18)
            .padding(.bottom, 12)

            Rectangle().fill(MacDramaPalette.hairline).frame(height: 0.5)

            if loading && entries.isEmpty {
                ProgressView("正在解析目录…")
                    .tint(.white)
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
            } else {
                ScrollViewReader { proxy in
                    ScrollView {
                        LazyVStack(alignment: .leading, spacing: 0) {
                            if !isFromCache, let book = player.activeBook, !book.isPDFFile {
                                HStack(spacing: 10) {
                                    Text("缓存本书可显示原书完整章节名")
                                        .font(.system(size: 12))
                                        .foregroundStyle(.white.opacity(0.66))
                                    Spacer()
                                    Button {
                                        Task { await cacheBookAndReload() }
                                    } label: {
                                        if downloading {
                                            ProgressView().controlSize(.mini)
                                        } else {
                                            Text("缓存本书")
                                                .font(.system(size: 12, weight: .semibold))
                                                .foregroundStyle(MacDramaPalette.inkOnLight)
                                                .padding(.horizontal, 12)
                                                .frame(height: 26)
                                                .background(Color.white.opacity(0.92), in: Capsule())
                                        }
                                    }
                                    .buttonStyle(MacShuxiPressStyle())
                                    .disabled(downloading)
                                }
                                .padding(.vertical, 12)
                                Rectangle().fill(MacDramaPalette.hairline).frame(height: 0.5)
                            }

                            ForEach(entries) { item in
                                let current = item.chapterIndex == highlighted
                                Button {
                                    player.jumpToChapter(item.chapterIndex)
                                    dismiss()
                                } label: {
                                    HStack(spacing: 10) {
                                        if current {
                                            Circle()
                                                .fill(MacDramaPalette.spokenAmber)
                                                .frame(width: 6, height: 6)
                                        }
                                        Text(item.title)
                                            .font(.system(size: 13.5, weight: current ? .semibold : .regular))
                                            .foregroundStyle(current ? MacDramaPalette.spokenAmber : .white.opacity(0.86))
                                            .frame(maxWidth: .infinity, alignment: .leading)
                                            .lineLimit(2)
                                    }
                                    .padding(.vertical, 11)
                                    .contentShape(Rectangle())
                                }
                                .buttonStyle(.plain)
                                .id(item.chapterIndex)
                                Rectangle().fill(Color.white.opacity(0.08)).frame(height: 0.5)
                            }
                        }
                        .padding(.horizontal, 22)
                        .padding(.bottom, 24)
                    }
                    .task(id: entries.count) {
                        guard !entries.isEmpty else { return }
                        await Task.yield()
                        if !Task.isCancelled {
                            proxy.scrollTo(highlighted, anchor: .center)
                        }
                    }
                }
            }
        }
        .frame(width: 440, height: 540)
        .background(MacDramaPalette.backdropBase)
        .preferredColorScheme(.dark)
        .task { await loadEntries() }
    }

    private func loadEntries() async {
        guard let book = player.activeBook else { return }
        loading = true
        defer { loading = false }

        if life.books.local.isDownloaded(bookId: book.id, ext: book.readerExt) {
            let localURL = life.books.local.localURL(for: book.id, ext: book.readerExt)
            if book.isPDFFile, let pdf = PDFDocument(url: localURL) {
                entries = (0..<pdf.pageCount).map {
                    BookEpubStreamArchive.EpubTOCItem(chapterIndex: $0, title: "第 \($0 + 1) 页")
                }
                isFromCache = true
                return
            }
            if let archive = BookEpubStreamArchive.open(fileURL: localURL) {
                let toc = archive.extractTOCEntries()
                if !toc.isEmpty {
                    entries = toc
                    isFromCache = true
                    return
                }
            }
        }

        let count = max(player.totalChapters, player.activeChapterIndex + 1, 1)
        entries = (0..<count).map { idx in
            let title = (idx == player.activeChapterIndex && !player.activeChapterTitle.isEmpty)
                ? player.activeChapterTitle
                : "第 \(idx + 1) 节"
            return BookEpubStreamArchive.EpubTOCItem(chapterIndex: idx, title: title)
        }
        isFromCache = false
    }

    private func cacheBookAndReload() async {
        guard let book = player.activeBook else { return }
        downloading = true
        await life.downloadBookForOffline(book)
        downloading = false
        await loadEntries()
    }
}

import PDFKit
import SwiftUI

/// 台本统一使用朗读目录，跳章时同步切换音频，保留当前的听书界面。
struct ShuxiHeadlessTOCSheet: View {
    @Environment(ShuxiModel.self) private var life
    @Environment(\.dismiss) private var dismiss

    @Bindable var tts: BookTTSPlayer

    @State private var entries: [BookEpubStreamArchive.EpubTOCItem] = []
    @State private var loading = false
    @State private var downloading = false
    @State private var isFromCache = false

    static func highlightedIndex(_ indices: [Int], chapter: Int) -> Int {
        indices.filter { $0 <= chapter }.max() ?? chapter
    }

    var body: some View {
        NavigationStack {
            Group {
                if loading && entries.isEmpty {
                    ProgressView("正在解析目录…")
                        .tint(.white)
                        .frame(maxWidth: .infinity, maxHeight: .infinity)
                } else {
                    tocListView
                }
            }
            .foregroundStyle(.white)
            .background(ShuxiDramaPalette.backdropBase.ignoresSafeArea())
            .navigationTitle("章节目录")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("关闭") { dismiss() }
                }
            }
            .task { await loadEntries() }
        }
        .preferredColorScheme(.dark)
    }

    private var tocListView: some View {
        let currentHighlightedIndex = Self.highlightedIndex(entries.map(\.chapterIndex), chapter: tts.activeChapterIndex)
        return ScrollViewReader { proxy in
            ScrollView {
                LazyVStack(alignment: .leading, spacing: 0) {
                    if !isFromCache, let book = tts.activeBook, !book.isPDFFile {
                        HStack(spacing: 10) {
                            Text("缓存本书可显示原书完整章节名")
                                .font(.caption)
                                .foregroundStyle(.white.opacity(0.65))
                            Spacer(minLength: 8)
                            Button {
                                Task { await cacheBookAndReload() }
                            } label: {
                                if downloading {
                                    ProgressView().controlSize(.mini).tint(ShuxiDramaPalette.inkOnLight)
                                } else {
                                    Text("缓存")
                                        .font(.caption.weight(.semibold))
                                        .foregroundStyle(ShuxiDramaPalette.inkOnLight)
                                        .padding(.horizontal, 12)
                                        .frame(height: 28)
                                        .background(Color.white.opacity(0.92), in: Capsule())
                                }
                            }
                            .buttonStyle(.plain)
                            .disabled(downloading)
                        }
                        .padding(.vertical, 12)
                        Divider().overlay(.white.opacity(0.10))
                    }

                    ForEach(entries) { item in
                        let current = item.chapterIndex == currentHighlightedIndex
                        Button {
                            HibiHaptics.selection()
                            tts.jumpToChapter(item.chapterIndex)
                            dismiss()
                        } label: {
                            HStack(spacing: 10) {
                                if current {
                                    Circle()
                                        .fill(ShuxiDramaPalette.spokenAmber)
                                        .frame(width: 6, height: 6)
                                }
                                Text(item.title)
                                    .font(.body.weight(current ? .semibold : .regular))
                                    .foregroundStyle(current ? ShuxiDramaPalette.spokenAmber : .white.opacity(0.86))
                                    .frame(maxWidth: .infinity, alignment: .leading)
                                    .lineLimit(2)
                                    .multilineTextAlignment(.leading)
                            }
                            .padding(.vertical, 13)
                            .contentShape(Rectangle())
                        }
                        .buttonStyle(.plain)
                        .accessibilityAddTraits(current ? .isSelected : [])
                        .id(item.chapterIndex)
                        Divider().overlay(.white.opacity(0.08))
                    }
                }
                .padding(.horizontal, 20)
                .padding(.bottom, 28)
            }
            .task(id: entries.count) {
                guard !entries.isEmpty else { return }
                await Task.yield()
                if !Task.isCancelled { proxy.scrollTo(currentHighlightedIndex, anchor: .center) }
            }
        }
    }

    private func loadEntries() async {
        guard let book = tts.activeBook else { return }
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

        let count = max(tts.activeTotalChapters, tts.activeChapterIndex + 1, 1)
        entries = (0..<count).map { idx in
            let title = (idx == tts.activeChapterIndex && !tts.activeChapterTitle.isEmpty)
                ? tts.activeChapterTitle
                : "第 \(idx + 1) 节"
            return BookEpubStreamArchive.EpubTOCItem(chapterIndex: idx, title: title)
        }
        isFromCache = false
    }

    private func cacheBookAndReload() async {
        guard let book = tts.activeBook else { return }
        downloading = true
        await life.downloadBookForOffline(book)
        downloading = false
        await loadEntries()
        if isFromCache, !book.isPDFFile {
            let refined = BookTTSPlayer.refineChapterTitle(
                current: tts.activeChapterTitle,
                book: book,
                chapterIndex: tts.activeChapterIndex,
                localStore: life.books.local
            )
            tts.syncChapterTitleFromReader(refined)
        }
    }
}

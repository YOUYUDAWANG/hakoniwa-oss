import SwiftUI

struct MacReaderContainer: View {
    @Environment(ShuxiModel.self) private var life
    let book: LibraryBook

    var body: some View {
        Group {
            if book.id < 0, book.localExt == "manga" {
                let mangaId = -book.id
                let title = life.books.mangaStore.shelfById[mangaId]
                    ?? life.books.mangaShelf.first(where: { $0.id == mangaId })
                    ?? MangaTitle(id: mangaId, title: book.displayTitle, lang: life.books.mangaStore.selectedLang.rawValue)
                MacComicReaderView(source: .onlineManga(title))
            } else if book.isPDFFile {
                MacPDFReaderView(book: book)
            } else if book.isComicFile {
                MacComicReaderView(source: .cbz(book))
            } else if book.openableInReader {
                MacEPUBReaderView(book: book, localStore: life.books.local, fontStore: life.books.fonts)
            } else {
                MacFormatPlaceholder(
                    book: book,
                    title: "这个格式暂时只能保存",
                    message: "当前暂不支持直接打开 \(book.localExt.uppercased())，原文件已保留在本机，可使用其他应用打开。"
                )
            }
        }
    }
}

private struct MacFormatPlaceholder: View {
    @Environment(ShuxiModel.self) private var life
    let book: LibraryBook
    let title: String
    let message: String

    var body: some View {
        VStack(spacing: 16) {
            MacBookCover(book: book)
                .frame(width: 108, height: 158)
            Text(title)
                .font(.system(size: 20, weight: .semibold))
                .foregroundStyle(MacShuxiTheme.label)
            Text(message)
                .font(.system(size: 13))
                .foregroundStyle(MacShuxiTheme.labelSecondary)
                .multilineTextAlignment(.center)
                .frame(maxWidth: 440)
            Button("回书架") {
                life.books.activeReader = nil
            }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .background(MacShuxiTheme.canvas)
    }
}

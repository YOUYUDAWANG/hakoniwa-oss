import CoreSpotlight
import Foundation
import UIKit
import UniformTypeIdentifiers

// MARK: - 系统 Spotlight 书库索引（输入书名/作者直接搜到箱庭的书并直达阅读器）

enum BookSpotlightIndexer {
    static let domainIdentifier = "org.hakoniwa.shuxi.books"

    static func identifier(for bookId: Int) -> String {
        "shuxi://books/\(bookId)"
    }

    static func index(books: [LibraryBook], localStore: BookLocalStore = .shared) {
        let items: [CSSearchableItem] = books.prefix(200).map { book in
            let attrs = CSSearchableItemAttributeSet(contentType: UTType(filenameExtension: "epub") ?? .content)
            attrs.title = book.displayTitle
            attrs.contentDescription = [book.authors, book.reading.chapterTitle].filter { !$0.isEmpty }.joined(separator: " · ")
            attrs.keywords = [book.title, book.authors, book.fileExtension.uppercased()] + book.shelfTags
            if let coverData = localStore.cachedCover(bookId: book.id),
               let img = UIImage(data: coverData) {
                attrs.thumbnailData = resizedJPEG(img, maxEdge: 220)
            }
            return CSSearchableItem(
                uniqueIdentifier: identifier(for: book.id),
                domainIdentifier: domainIdentifier,
                attributeSet: attrs
            )
        }
        CSSearchableIndex.default().deleteSearchableItems(withDomainIdentifiers: [domainIdentifier]) { _ in
            guard !items.isEmpty else { return }
            CSSearchableIndex.default().indexSearchableItems(items)
        }
    }

    static func remove(bookId: Int) {
        CSSearchableIndex.default().deleteSearchableItems(withIdentifiers: [identifier(for: bookId)])
    }

    static func resizedJPEG(_ image: UIImage, maxEdge: CGFloat) -> Data? {
        let sz = image.size
        let longest = max(sz.width, sz.height)
        guard longest > 0 else { return nil }
        let scale = min(1.0, maxEdge / longest)
        let target = CGSize(width: max(1, (sz.width * scale).rounded()), height: max(1, (sz.height * scale).rounded()))
        let renderer = UIGraphicsImageRenderer(size: target)
        let out = renderer.image { _ in image.draw(in: CGRect(origin: .zero, size: target)) }
        return out.jpegData(compressionQuality: 0.78)
    }
}

// MARK: - 桌面/锁屏「继续阅读」小组件同步

enum BookWidgetSync {
    static func sync(book: LibraryBook?, localStore: BookLocalStore = .shared, reloadWidgets: Bool = true) {
        guard localStore === BookLocalStore.shared else { return }
        guard let book else {
            ShuxiSharedBridge.shared.saveReadingSnapshot(nil, reloadWidgets: reloadWidgets)
            return
        }
        var coverJPEG: Data?
        var coverFileName: String?
        if let raw = localStore.cachedCover(bookId: book.id), let img = UIImage(data: raw),
           let jpeg = BookSpotlightIndexer.resizedJPEG(img, maxEdge: 260) {
            coverJPEG = jpeg
            coverFileName = "book-\(book.id).jpg"
        }
        let snap = SharedReadingWidgetSnapshot(
            bookId: book.id,
            title: book.displayTitle,
            authors: book.authors,
            chapterTitle: book.reading.chapterTitle,
            fraction: book.reading.fraction,
            coverFileName: coverFileName,
            updatedAt: Date()
        )
        ShuxiSharedBridge.shared.saveReadingSnapshot(snap, coverJPEG: coverJPEG, reloadWidgets: reloadWidgets)
    }
}

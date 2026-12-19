import Foundation

/// Mac 没有 UIKit 触觉反馈；共享阅读逻辑保留同一调用点，桌面端这里为空实现。
enum HibiHaptics {
    static func light() {}
    static func selection() {}
    static func success() {}
}

enum ShuxiAppGroup {
    static let id = "example.com"
    static let urlScheme = "shuxi"
    static let readingSnapshotKey = "shuxi.widget.readingSnapshot.v1"
}

/// iOS 的 Spotlight 与小组件同步不属于 Mac 首版；共享书架逻辑仍走同一接口。
enum BookSpotlightIndexer {
    static func index(books: [LibraryBook], localStore: BookLocalStore) {}
    static func remove(bookId: Int) {}
}

enum BookWidgetSync {
    static func sync(book: LibraryBook?, localStore: BookLocalStore) {}
}

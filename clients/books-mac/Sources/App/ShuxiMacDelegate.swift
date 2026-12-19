import AppKit
import Foundation

extension Notification.Name {
    /// Posted synchronously on `@MainActor` right before app termination so any open reader
    /// (EPUB / PDF / Comic) flushes its latest page/CFI into pending progress before outbox sync runs.
    static let shuxiWillTerminateFlushReaders = Notification.Name("org.hakoniwa.shuxi.willTerminateFlushReaders")
}

/// 书箱在 Mac 上「关掉窗口」不等于退出：Cmd-W 之后进程还在，
/// 离线写的进度、划线与书签仍要有一个真正落地的时机，所以这里接管应用级退出。
@MainActor
final class ShuxiMacDelegate: NSObject, NSApplicationDelegate {
    private var store: ShuxiModel?
    private var finishOnce: (() -> Void)?
    private var pendingOpenURLs: [URL] = []
    private var recentHandledURLs: [String: Date] = [:]
    /// 测试可替换退出回执钩子，避免在 XCTest 宿主进程里触发真实 `NSApplication.reply(toApplicationShouldTerminate:)`。
    var terminationReplyHandler: ((NSApplication, Bool) -> Void)?

    func bind(_ store: ShuxiModel) {
        self.store = store
        if !pendingOpenURLs.isEmpty {
            let queued = pendingOpenURLs
            pendingOpenURLs.removeAll()
            handleOpenURLs(queued)
        }
    }

    /// 接管 Finder 双击/右键「打开方式」打开的 `.epub`/`.pdf`/`.cbz` 等电子书文件，以及 `shuxi://` 深链。
    func application(_ application: NSApplication, open urls: [URL]) {
        handleOpenURLs(urls)
    }

    func handleOpenURLs(_ urls: [URL]) {
        guard !urls.isEmpty else { return }
        guard let store else {
            pendingOpenURLs.append(contentsOf: urls)
            return
        }
        let now = Date()
        recentHandledURLs = recentHandledURLs.filter { now.timeIntervalSince($0.value) < 1.2 }

        var fileURLs: [URL] = []
        var deepLinks: [URL] = []
        for url in urls {
            let key = url.standardizedFileURL.absoluteString
            if let last = recentHandledURLs[key], now.timeIntervalSince(last) < 1.0 {
                continue
            }
            recentHandledURLs[key] = now
            if url.isFileURL {
                fileURLs.append(url)
            } else if url.scheme?.lowercased() == ShuxiAppGroup.urlScheme {
                deepLinks.append(url)
            }
        }

        if !deepLinks.isEmpty {
            for link in deepLinks {
                store.handleDeepLink(link)
            }
            NSApp?.activate(ignoringOtherApps: true)
        }

        if !fileURLs.isEmpty {
            NSApp?.activate(ignoringOtherApps: true)
            Task { @MainActor in
                var lastReadable: LibraryBook?
                for fileURL in fileURLs {
                    let ext = fileURL.pathExtension.lowercased()
                    guard BookLocalStore.uploadExts.contains(ext) else {
                        store.showNotice("暂不支持打开 .\(ext.isEmpty ? "unknown" : ext) 文件")
                        continue
                    }
                    if let imported = await store.importLocalFileCopy(fileURL, askBeforeCloudSync: true, openAfterImport: fileURLs.count == 1),
                       imported.openableInReader {
                        lastReadable = imported
                    }
                }
                if fileURLs.count > 1, let lastReadable {
                    store.books.readerDisplayMode = .originalText
                    store.books.activeReader = lastReadable
                }
            }
        }
    }

    /// ⌘Q、Dock 退出、注销与关机都会走这里；先让当前活跃阅读器把最后一次翻页立即写入待报队列，再推上去。
    ///
    /// 最多等两秒补传，超时或失败都放行：用户按的 ⌘Q 不能被离线队列扣住，
    /// 没推上去的部分本来就留在离线队列里，下次开书或联网时接着报。
    private func completeTermination() {
        guard let finish = finishOnce else { return }
        finishOnce = nil
        finish()
    }

    func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply {
        guard let store, finishOnce == nil else { return .terminateNow }
        NotificationCenter.default.post(name: .shuxiWillTerminateFlushReaders, object: nil)
        let replyHandler = terminationReplyHandler
        finishOnce = {
            if let replyHandler {
                replyHandler(sender, true)
            } else {
                sender.reply(toApplicationShouldTerminate: true)
            }
        }
        let snapshot = store
        Task { @MainActor [weak self] in
            await snapshot.flushAllOfflineBookData()
            self?.completeTermination()
        }
        Task { @MainActor [weak self] in
            try? await Task.sleep(for: .seconds(2))
            self?.completeTermination()
        }
        return .terminateLater
    }
}
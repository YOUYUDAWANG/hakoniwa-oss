import SDWebImage
import SwiftUI
import UIKit

/// 线程安全、可取消且防重复 JPEG 编码的 iOS 图片加载器（对齐 macOS `CinemaImageLoader` 不变量）。
enum CinemaIOSImageLoader {
    private static let fastCache: NSCache<NSString, UIImage> = {
        let c = NSCache<NSString, UIImage>()
        c.countLimit = 80
        c.totalCostLimit = 40 * 1024 * 1024
        return c
    }()

    private static func fastKey(_ raw: String, size: CGSize?) -> NSString {
        let w = Int(size?.width ?? 0)
        let h = Int(size?.height ?? 0)
        return "\(w)x\(h)|\(raw)" as NSString
    }

    static func clearFastCache() {
        fastCache.removeAllObjects()
    }

    static func fastCached(rawKey: String, targetPixelSize: CGSize? = nil) -> UIImage? {
        fastCache.object(forKey: fastKey(rawKey, size: targetPixelSize))
    }

    /// 构造零重复 JPEG 编码的 SDWebImage Context：
    /// - 服务端已含 `?w=` 缩略参数时直接按原图解码；
    /// - 客户端本地降采样时仅把缩略图存内存、原图字节存盘，杜绝滚动期间反复编码写盘。
    static func sdContext(for url: URL, targetPixelSize: CGSize?) -> [SDWebImageContextOption: Any]? {
        var context: [SDWebImageContextOption: Any] = [:]
        let alreadySizedByServer = url.query?.contains("w=") == true
        if !alreadySizedByServer, let size = targetPixelSize, size.width > 0, size.height > 0 {
            context[.imageThumbnailPixelSize] = NSValue(cgSize: size)
            context[.storeCacheType] = SDImageCacheType.memory.rawValue
            context[.originalStoreCacheType] = SDImageCacheType.disk.rawValue
        }
        return context.isEmpty ? nil : context
    }

    private final class OpBox: @unchecked Sendable {
        private let lock = NSLock()
        private var op: SDWebImageOperation?
        private var cancelled = false
        private var onCancelHandler: (() -> Void)?

        func bind(operation: SDWebImageOperation?, onCancel: @escaping () -> Void) {
            lock.lock()
            let shouldCancel = cancelled
            if !shouldCancel {
                self.op = operation
                self.onCancelHandler = onCancel
            }
            lock.unlock()
            if shouldCancel {
                operation?.cancel()
                onCancel()
            }
        }

        func cancel() {
            lock.lock()
            cancelled = true
            let current = op
            let handler = onCancelHandler
            op = nil
            onCancelHandler = nil
            lock.unlock()
            current?.cancel()
            handler?()
        }
    }

    static func load(
        url: URL,
        rawKey: String? = nil,
        targetPixelSize: CGSize? = nil,
        options extraOptions: SDWebImageOptions = [.retryFailed, .scaleDownLargeImages, .handleCookies]
    ) async -> UIImage? {
        let lookupKey = rawKey ?? url.absoluteString
        let fKey = fastKey(lookupKey, size: targetPixelSize)
        if let hit = fastCache.object(forKey: fKey) {
            return hit
        }

        let context = sdContext(for: url, targetPixelSize: targetPixelSize)
        if let cacheKey = SDWebImageManager.shared.cacheKey(for: url, context: context),
           let cached = SDImageCache.shared.imageFromMemoryCache(forKey: cacheKey) {
            storeInFastCache(cached, key: fKey)
            return cached
        }
        if Task.isCancelled { return nil }

        let opBox = OpBox()
        let img = await withTaskCancellationHandler {
            await withCheckedContinuation { (continuation: CheckedContinuation<UIImage?, Never>) in
                let resumeLock = NSLock()
                var resumed = false
                let finish: (UIImage?) -> Void = { image in
                    resumeLock.lock()
                    guard !resumed else {
                        resumeLock.unlock()
                        return
                    }
                    resumed = true
                    resumeLock.unlock()
                    continuation.resume(returning: image)
                }

                let op = SDWebImageManager.shared.loadImage(
                    with: url,
                    options: extraOptions,
                    context: context,
                    progress: nil
                ) { img, _, _, _, finished, _ in
                    if finished {
                        finish(img)
                    }
                }
                if op == nil {
                    finish(nil)
                } else {
                    opBox.bind(operation: op) {
                        finish(nil)
                    }
                }
            }
        } onCancel: {
            opBox.cancel()
        }

        if let img {
            storeInFastCache(img, key: fKey)
        }
        return img
    }

    private static func storeInFastCache(_ img: UIImage, key: NSString) {
        let cost: Int
        if let cg = img.cgImage {
            cost = max(1, cg.bytesPerRow * cg.height)
        } else {
            cost = max(1, Int(img.size.width * img.size.height * img.scale * img.scale * 4))
        }
        fastCache.setObject(img, forKey: key, cost: cost)
    }
}

struct CinemaIOSRemoteImage: View {
    let urlString: String?
    var fallbackSymbol: String = "film"
    var contentMode: ContentMode = .fill
    var targetPixelSize: CGSize = CGSize(width: 480, height: 720)

    @State private var image: UIImage?
    @State private var loadedKey: String?

    var body: some View {
        ZStack {
            CinemaIOSTheme.surface
            if let image {
                Image(uiImage: image)
                    .resizable()
                    .aspectRatio(contentMode: contentMode)
                    .transition(.opacity.animation(.easeOut(duration: 0.18)))
            } else {
                Image(systemName: fallbackSymbol)
                    .font(.system(size: 24, weight: .light))
                    .foregroundStyle(CinemaIOSTheme.tertiary)
            }
        }
        .task(id: urlString ?? "") {
            await load()
        }
    }

    private func load() async {
        guard let raw = urlString, !raw.isEmpty, let url = CinemaImageBridge.shared.url(raw) else {
            image = nil
            loadedKey = nil
            return
        }
        if loadedKey == raw, image != nil { return }
        if let mem = CinemaIOSImageLoader.fastCached(rawKey: raw, targetPixelSize: targetPixelSize) {
            loadedKey = raw
            image = mem
            return
        }
        if loadedKey != raw {
            image = nil
            loadedKey = raw
        }
        let fetched = await CinemaIOSImageLoader.load(
            url: url,
            rawKey: raw,
            targetPixelSize: targetPixelSize.width > 0 && targetPixelSize.height > 0 ? targetPixelSize : nil
        )
        guard !Task.isCancelled, loadedKey == raw else { return }
        image = fetched
    }
}

struct CinemaIOSLogoOrTitle: View {
    let logoURL: String?
    let title: String
    var maxHeight: CGFloat = 76
    var fontSize: CGFloat = 28

    @State private var logoImage: UIImage?
    @State private var loadedURL: String?

    var body: some View {
        Group {
            if let logoImage {
                Image(uiImage: logoImage)
                    .resizable()
                    .aspectRatio(contentMode: .fit)
                    .frame(maxWidth: 260, maxHeight: maxHeight, alignment: .leading)
                    .shadow(color: .black.opacity(0.5), radius: 10, y: 2)
            } else {
                Text(title)
                    .font(.system(size: fontSize, weight: .bold))
                    .tracking(-0.6)
                    .foregroundStyle(CinemaIOSTheme.primary)
                    .lineLimit(2)
                    .shadow(color: .black.opacity(0.55), radius: 12, y: 2)
            }
        }
        .task(id: logoURL ?? "") {
            guard let raw = logoURL, !raw.isEmpty, let url = CinemaImageBridge.shared.url(raw) else {
                logoImage = nil
                loadedURL = nil
                return
            }
            if loadedURL == raw, logoImage != nil { return }
            if let mem = CinemaIOSImageLoader.fastCached(rawKey: raw, targetPixelSize: nil) {
                loadedURL = raw
                logoImage = mem
                return
            }
            logoImage = nil
            loadedURL = raw
            let fetched = await CinemaIOSImageLoader.load(
                url: url,
                rawKey: raw,
                targetPixelSize: nil,
                options: [.retryFailed, .handleCookies]
            )
            guard !Task.isCancelled, loadedURL == raw else { return }
            logoImage = fetched
        }
    }
}

struct CinemaIOSDoubanLabel: View {
    @Environment(CinemaStore.self) private var store
    let id: String?
    var initial: DoubanRating? = nil
    var showVotes: Bool = false

    private var rating: DoubanRating? {
        initial ?? id.flatMap { store.discovery.douban[$0] }
    }

    var body: some View {
        Group {
            if let rating, let label = rating.label {
                HStack(spacing: 4) {
                    Text(label)
                        .foregroundStyle(CinemaIOSTheme.doubanGreen)
                    if showVotes, let votes = rating.votes, votes > 0 {
                        Text("(\(votes.formatted()))")
                            .foregroundStyle(CinemaIOSTheme.tertiary)
                    }
                }
            }
        }
        .task(id: id ?? "") {
            guard initial == nil, let id, !id.isEmpty else { return }
            await store.discovery.loadDouban(id, client: store.client)
        }
    }
}

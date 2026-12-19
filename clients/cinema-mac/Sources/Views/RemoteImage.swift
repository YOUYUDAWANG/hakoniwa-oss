import AppKit
import CoreImage
import SDWebImage
import SwiftUI

/// 可取消、按槽位降采样、支持多图源降级链的异步图片组件（O(1) NSCache 极速命中，零 body URLComponents 开销）。
struct RemoteImage: View, Equatable {
    let candidates: [String]
    var contentMode: ContentMode = .fill
    var cornerRadius: CGFloat = 0
    var placeholderColor: Color = CinemaTheme.surface
    var targetPixelSize: CGSize? = nil
    var fallbackSymbol: String? = nil
    var loadDelayMs: Int = 0
    var highPriority: Bool = false

    @State private var image: NSImage?
    @State private var loadedKey: String?
    @State private var failedAll = false
    @State private var loadedFromMemory = false

    static func == (lhs: RemoteImage, rhs: RemoteImage) -> Bool {
        lhs.candidates == rhs.candidates
            && lhs.contentMode == rhs.contentMode
            && lhs.cornerRadius == rhs.cornerRadius
            && lhs.targetPixelSize == rhs.targetPixelSize
            && lhs.fallbackSymbol == rhs.fallbackSymbol
    }

    init(
        urlString: String?,
        contentMode: ContentMode = .fill,
        cornerRadius: CGFloat = 0,
        placeholderColor: Color = CinemaTheme.surface,
        targetPixelSize: CGSize? = nil,
        fallbackSymbol: String? = nil,
        loadDelayMs: Int = 0,
        highPriority: Bool = false
    ) {
        let list = urlString.flatMap { $0.isEmpty ? nil : [$0] } ?? []
        self.candidates = list
        self.contentMode = contentMode
        self.cornerRadius = cornerRadius
        self.placeholderColor = placeholderColor
        self.targetPixelSize = targetPixelSize
        self.fallbackSymbol = fallbackSymbol
        self.loadDelayMs = loadDelayMs
        self.highPriority = highPriority
        if let hit = CinemaImageLoader.fastCached(candidates: list, targetPixelSize: targetPixelSize) {
            _image = State(initialValue: hit)
            _loadedKey = State(initialValue: list.joined(separator: "|"))
            _loadedFromMemory = State(initialValue: true)
        }
    }

    init(
        candidates: [String?],
        contentMode: ContentMode = .fill,
        cornerRadius: CGFloat = 0,
        placeholderColor: Color = CinemaTheme.surface,
        targetPixelSize: CGSize? = nil,
        fallbackSymbol: String? = nil,
        loadDelayMs: Int = 0,
        highPriority: Bool = false
    ) {
        let list = candidates.compactMap { s -> String? in
            guard let s, !s.isEmpty else { return nil }
            return s
        }
        self.candidates = list
        self.contentMode = contentMode
        self.cornerRadius = cornerRadius
        self.placeholderColor = placeholderColor
        self.targetPixelSize = targetPixelSize
        self.fallbackSymbol = fallbackSymbol
        self.loadDelayMs = loadDelayMs
        self.highPriority = highPriority
        if let hit = CinemaImageLoader.fastCached(candidates: list, targetPixelSize: targetPixelSize) {
            _image = State(initialValue: hit)
            _loadedKey = State(initialValue: list.joined(separator: "|"))
            _loadedFromMemory = State(initialValue: true)
        }
    }

    private var candidateKey: String {
        candidates.joined(separator: "|")
    }

    var body: some View {
        ZStack {
            if cornerRadius > 0 {
                RoundedRectangle(cornerRadius: cornerRadius, style: .continuous)
                    .fill(placeholderColor)
            } else {
                placeholderColor
            }

            if let image {
                Image(nsImage: image)
                    .resizable()
                    .aspectRatio(contentMode: contentMode)
            } else if failedAll, let fallbackSymbol {
                Image(systemName: fallbackSymbol)
                    .font(.system(size: 24, weight: .light))
                    .foregroundStyle(CinemaTheme.tertiary)
            }
        }
        .clipped()
        .task(id: candidateKey) {
            await loadChain()
        }
    }

    @MainActor
    private func loadChain() async {
        guard !candidates.isEmpty else {
            image = nil
            loadedKey = nil
            failedAll = true
            return
        }
        if loadedKey == candidateKey, image != nil { return }
        failedAll = false

        if let mem = CinemaImageLoader.fastCached(candidates: candidates, targetPixelSize: targetPixelSize) {
            self.loadedFromMemory = true
            self.image = mem
            self.loadedKey = candidateKey
            self.failedAll = false
            return
        }
        if loadDelayMs > 0 {
            try? await Task.sleep(for: .milliseconds(loadDelayMs))
            if Task.isCancelled { return }
        }

        for raw in candidates {
            if Task.isCancelled { return }
            guard let url = CinemaImageBridge.shared.url(raw) else { continue }
            if let img = await CinemaImageLoader.load(url: url, rawKey: raw, targetPixelSize: targetPixelSize, highPriority: highPriority) {
                if Task.isCancelled { return }
                self.loadedFromMemory = false
                self.image = img
                self.loadedKey = candidateKey
                self.failedAll = false
                return
            }
        }
        if !Task.isCancelled {
            self.image = nil
            self.failedAll = true
        }
    }
}

/// 线程安全的 SDWebImage 异步加载器：带 O(1) NSCache 极速路径 + withTaskCancellationHandler 真实取消 + 离线预模糊。
enum CinemaImageLoader {
    private static let fastCache: NSCache<NSString, NSImage> = {
        let c = NSCache<NSString, NSImage>()
        c.countLimit = 180
        c.totalCostLimit = 96 * 1024 * 1024
        return c
    }()

    /// Metal 就绪 BGRA8888 CGImage 极速内存池：在后台线程完成一次性解码与像素格式对齐，主线程 `CALayer.contents = cgImage` 零拷贝直达 GPU。
    private static let fastCGCache: NSCache<NSString, CGImage> = {
        let c = NSCache<NSString, CGImage>()
        c.countLimit = 320
        c.totalCostLimit = 160 * 1024 * 1024
        return c
    }()

    private static let decodeQueue = DispatchQueue(label: "org.hakoniwa.cinema.imgdecode", qos: .userInitiated, attributes: .concurrent)
    private static let ciContext = CIContext(options: [.useSoftwareRenderer: false])

    private static func fastKey(_ raw: String, size: CGSize?, blurred: Bool = false) -> NSString {
        let w = Int(size?.width ?? 0)
        let h = Int(size?.height ?? 0)
        return (blurred ? "b|\(w)x\(h)|\(raw)" : "\(w)x\(h)|\(raw)") as NSString
    }

    static func clearFastCache() {
        fastCache.removeAllObjects()
        fastCGCache.removeAllObjects()
    }

    static func fastCached(candidates: [String], targetPixelSize: CGSize? = nil, blurred: Bool = false) -> NSImage? {
        for raw in candidates {
            if let hit = fastCache.object(forKey: fastKey(raw, size: targetPixelSize, blurred: blurred)) {
                return hit
            }
        }
        return nil
    }

    static func fastCachedCGImage(candidates: [String], targetPixelSize: CGSize? = nil) -> CGImage? {
        for raw in candidates {
            if let hit = fastCGCache.object(forKey: fastKey(raw, size: targetPixelSize)) {
                return hit
            }
        }
        return nil
    }

    static func storeFast(_ img: NSImage, rawKey: String, targetPixelSize: CGSize? = nil) {
        storeInFastCache(img, key: fastKey(rawKey, size: targetPixelSize))
    }

    /// 后台预解码为 Apple Silicon Metal 原生 BGRA8888 `CGImage`（彻底消除主线程 `layerContents` / `_platform_memmove` 掉帧）。
    static func decodeMetalReadyCGImageAsync(
        from image: NSImage,
        rawKey: String,
        targetPixelSize: CGSize,
        completion: @escaping @MainActor (CGImage?) -> Void
    ) {
        let key = fastKey(rawKey, size: targetPixelSize)
        if let hit = fastCGCache.object(forKey: key) {
            Task { @MainActor in completion(hit) }
            return
        }
        // 在主/回调线程只安全提取底层 CGImage 引用，真正像素光栅化放到 decodeQueue 后台执行
        let srcCG = image.cgImage(forProposedRect: nil, context: nil, hints: nil)
        let maxW = max(64, Int(targetPixelSize.width))
        let maxH = max(64, Int(targetPixelSize.height))
        decodeQueue.async {
            guard let src = srcCG else {
                DispatchQueue.main.async { completion(nil) }
                return
            }
            let decoded = makeBGRA8888CGImage(from: src, maxPixelWidth: maxW, maxPixelHeight: maxH) ?? src
            let cost = decoded.bytesPerRow * decoded.height
            fastCGCache.setObject(decoded, forKey: key, cost: max(1, cost))
            DispatchQueue.main.async {
                completion(decoded)
            }
        }
    }

    static func makeBGRA8888CGImage(from src: CGImage, maxPixelWidth: Int, maxPixelHeight: Int) -> CGImage? {
        let srcW = src.width
        let srcH = src.height
        guard srcW > 0, srcH > 0 else { return nil }
        let scale = min(1.0, min(Double(maxPixelWidth) / Double(srcW), Double(maxPixelHeight) / Double(srcH)))
        let dstW = max(1, Int((Double(srcW) * scale).rounded()))
        let dstH = max(1, Int((Double(srcH) * scale).rounded()))

        let bitmapInfo = CGBitmapInfo.byteOrder32Little.rawValue | CGImageAlphaInfo.premultipliedFirst.rawValue
        guard let ctx = CGContext(
            data: nil,
            width: dstW,
            height: dstH,
            bitsPerComponent: 8,
            bytesPerRow: 0,
            space: CGColorSpaceCreateDeviceRGB(),
            bitmapInfo: bitmapInfo
        ) else {
            return nil
        }
        ctx.interpolationQuality = .medium
        ctx.draw(src, in: CGRect(x: 0, y: 0, width: dstW, height: dstH))
        return ctx.makeImage()
    }

    /// 构造零重复 JPEG 编码的 SDWebImage Context：
    /// - 若 URL 已含服务端 `?w=` 缩略参数，直接按原图解码，零额外缩放与二次压缩；
    /// - 若需客户端本地降采样（如外站 Bangumi 封面或大剧照），仅把缩略图存内存缓存、原图字节存盘，彻底消除 `AppleJPEG` 重复编码 CPU 飙升。
    static func sdContext(for url: URL, targetPixelSize: CGSize?) -> [SDWebImageContextOption: Any]? {
        var context: [SDWebImageContextOption: Any] = [:]
        let alreadySizedByServer = url.query?.contains("w=") == true
        if !alreadySizedByServer, let size = targetPixelSize, size.width > 0, size.height > 0 {
            context[.imageThumbnailPixelSize] = NSValue(size: size)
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

    static func load(url: URL, rawKey: String? = nil, targetPixelSize: CGSize? = nil, highPriority: Bool = false) async -> NSImage? {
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

        var options: SDWebImageOptions = [.retryFailed, .scaleDownLargeImages]
        options.insert(highPriority ? .highPriority : .lowPriority)

        let opBox = OpBox()
        let img = await withTaskCancellationHandler {
            await withCheckedContinuation { (continuation: CheckedContinuation<NSImage?, Never>) in
                let resumeLock = NSLock()
                var resumed = false
                let finish: (NSImage?) -> Void = { img in
                    resumeLock.lock()
                    guard !resumed else {
                        resumeLock.unlock()
                        return
                    }
                    resumed = true
                    resumeLock.unlock()
                    continuation.resume(returning: img)
                }

                let op = SDWebImageManager.shared.loadImage(
                    with: url,
                    options: options,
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

    /// 离线后台预模糊（仅用于无横版剧照、用竖版海报托底的背景图），避免 SwiftUI 实时重算每帧高斯模糊。
    static func loadBlurredPosterBackdrop(url: URL, rawKey: String) async -> NSImage? {
        let size = CGSize(width: 360, height: 540)
        let bKey = fastKey(rawKey, size: size, blurred: true)
        if let hit = fastCache.object(forKey: bKey) { return hit }
        guard let rawImg = await load(url: url, rawKey: rawKey, targetPixelSize: size, highPriority: true),
              !Task.isCancelled else { return nil }

        let srcCG = rawImg.cgImage(forProposedRect: nil, context: nil, hints: nil)
        let imgSize = rawImg.size
        let blurred: NSImage? = await Task.detached(priority: .utility) {
            let ciIn: CIImage?
            if let srcCG {
                ciIn = CIImage(cgImage: srcCG)
            } else if let tiff = rawImg.tiffRepresentation {
                ciIn = CIImage(data: tiff)
            } else {
                ciIn = nil
            }
            guard let ciIn else { return rawImg }
            let clamped = ciIn.clampedToExtent()
            let blur = clamped.applyingGaussianBlur(sigma: 18)
            let cropped = blur.cropped(to: ciIn.extent)
            guard let cg = ciContext.createCGImage(cropped, from: ciIn.extent) else { return rawImg }
            return NSImage(cgImage: cg, size: imgSize)
        }.value

        if let blurred {
            storeInFastCache(blurred, key: bKey)
        }
        return blurred
    }

    private static func storeInFastCache(_ img: NSImage, key: NSString) {
        let cost: Int
        if let cg = img.cgImage(forProposedRect: nil, context: nil, hints: nil) {
            cost = max(1, cg.bytesPerRow * cg.height)
        } else {
            cost = max(1, Int(img.size.width * img.size.height * 16))
        }
        fastCache.setObject(img, forKey: key, cost: cost)
    }
}

/// 整页全视口氛围剧照铺底（零实时模糊、零全屏离屏 drawingGroup 内存飙升）：
/// - 横版剧照降采样至 960×540（与大屏幕暗纱后视觉一致、像素开销降 2.25×）；
/// - 竖版海报回退采用后台一次性 CoreImage 预模糊并缓存，滚动与悬停全程 0ms 模糊开销；
/// - 支持连续 `deepProgress`（0...1）平滑压暗，彻底消除 140pt/344pt 跳阶硬切并还原电影剧照胶片通透感。
struct CinemaBackdropStage: View {
    let urlString: String?
    let isPosterFallback: Bool
    let isDeep: Bool
    var deepProgress: Double? = nil

    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @State private var baseImage: NSImage?
    @State private var baseIsPoster = false
    @State private var nextImage: NSImage?
    @State private var nextIsPoster = false
    @State private var nextOpacity: Double = 0
    @State private var activeURL: String?

    private var effectiveDepth: Double {
        if let deepProgress {
            return max(0, min(1, deepProgress))
        }
        return isDeep ? 1.0 : 0.0
    }

    var body: some View {
        ZStack {
            CinemaTheme.canvas

            if let baseImage {
                backdropImageView(image: baseImage, isPoster: baseIsPoster)
            }
            if let nextImage {
                backdropImageView(image: nextImage, isPoster: nextIsPoster)
                    .opacity(nextOpacity)
            }

            // 胶片级双层柔和暗纱（左侧轻压保字锐利、底部自然融进暖黑画布，保留右侧剧照通透呼吸感）
            LinearGradient(
                stops: [
                    .init(color: CinemaTheme.canvas.opacity(0.76), location: 0.0),
                    .init(color: CinemaTheme.canvas.opacity(0.32), location: 0.36),
                    .init(color: .clear, location: 0.68),
                ],
                startPoint: .leading,
                endPoint: .trailing
            )
            LinearGradient(
                stops: [
                    .init(color: CinemaTheme.canvas.opacity(0.34), location: 0.0),
                    .init(color: .clear, location: 0.16),
                    .init(color: CinemaTheme.canvas.opacity(0.28), location: 0.48),
                    .init(color: CinemaTheme.canvas.opacity(0.84), location: 0.78),
                    .init(color: CinemaTheme.canvas, location: 1.0),
                ],
                startPoint: .top,
                endPoint: .bottom
            )

            // 连续滚深/搜索态柔暗幕布：无跳阶、零 GPU 模糊重算
            CinemaTheme.canvas
                .opacity(effectiveDepth * 0.76)
                .animation(deepProgress == nil && !reduceMotion ? .easeOut(duration: 0.24) : .none, value: effectiveDepth)
        }
        .ignoresSafeArea()
        .allowsHitTesting(false)
        .task(id: urlString) {
            await transitionTo(urlString: urlString, isPoster: isPosterFallback)
        }
    }

    private func backdropImageView(image: NSImage, isPoster: Bool) -> some View {
        Color.clear
            .overlay(alignment: .top) {
                Image(nsImage: image)
                    .resizable()
                    .aspectRatio(contentMode: .fill)
                    .opacity(isPoster ? 0.72 : 1.0)
            }
            .clipped()
    }

    @MainActor
    private func transitionTo(urlString: String?, isPoster: Bool) async {
        guard let urlString, !urlString.isEmpty else { return }
        if activeURL == urlString, baseImage != nil { return }
        guard let url = CinemaImageBridge.shared.url(urlString) else { return }

        let img: NSImage?
        if isPoster {
            img = await CinemaImageLoader.loadBlurredPosterBackdrop(url: url, rawKey: urlString)
        } else {
            img = await CinemaImageLoader.load(url: url, rawKey: urlString, targetPixelSize: CGSize(width: 960, height: 540), highPriority: true)
        }
        guard let img, !Task.isCancelled else { return }

        activeURL = urlString
        if baseImage == nil || reduceMotion {
            baseImage = img
            baseIsPoster = isPoster
            nextImage = nil
            nextOpacity = 0
            return
        }

        nextImage = img
        nextIsPoster = isPoster
        nextOpacity = 0
        withAnimation(.easeOut(duration: 0.30)) {
            nextOpacity = 1
        }
        try? await Task.sleep(for: .milliseconds(320))
        guard !Task.isCancelled, activeURL == urlString else { return }
        baseImage = img
        baseIsPoster = isPoster
        nextImage = nil
        nextOpacity = 0
    }
}

/// 官方 Logo 或大标题自动无缝回退组件（对标 Swiftfin：Logo 404/加载中自动显示标题，绝不留空白标题槽）。
struct CinemaLogoOrTitle: View {
    let logoURL: String?
    let title: String
    var maxWidth: CGFloat = 420
    var maxHeight: CGFloat = 106
    var fontSize: CGFloat = 40

    @State private var logoImage: NSImage?
    @State private var loadedURL: String?

    var body: some View {
        Group {
            if let logoImage {
                Image(nsImage: logoImage)
                    .resizable()
                    .aspectRatio(contentMode: .fit)
                    .frame(maxWidth: maxWidth, maxHeight: maxHeight, alignment: .leading)
                    .shadow(color: .black.opacity(0.42), radius: 12, y: 3)
            } else {
                Text(verbatim: title)
                    .font(.system(size: fontSize, weight: .bold))
                    .tracking(-1.0)
                    .foregroundStyle(CinemaTheme.primary)
                    .lineLimit(2)
                    .shadow(color: .black.opacity(0.42), radius: 12, y: 2)
            }
        }
        .task(id: logoURL) {
            guard let logoURL, !logoURL.isEmpty else {
                logoImage = nil
                loadedURL = nil
                return
            }
            if loadedURL == logoURL, logoImage != nil { return }
            let targetSize = CGSize(width: maxWidth * 2, height: maxHeight * 2)
            // 先查 O(1) 内存缓存无缝直切；未命中立即清掉上一部片的旧 Logo，彻底根治 A 片 Logo + B 片信息的串帧错乱
            if let hit = CinemaImageLoader.fastCached(candidates: [logoURL], targetPixelSize: targetSize) {
                self.logoImage = hit
                self.loadedURL = logoURL
                return
            }
            self.logoImage = nil
            self.loadedURL = nil
            guard let url = CinemaImageBridge.shared.url(logoURL) else {
                return
            }
            let img = await CinemaImageLoader.load(
                url: url,
                rawKey: logoURL,
                targetPixelSize: targetSize,
                highPriority: true
            )
            if !Task.isCancelled {
                self.logoImage = img
                self.loadedURL = img != nil ? logoURL : nil
            }
        }
    }
}

/// 暗场柔光骨架屏占位卡（加载片库时替代孤单菊花，尊重系统减弱动态效果）。
struct CinemaSkeletonGrid: View {
    let wide: Bool
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @State private var shimmer = false

    var body: some View {
        let columns = wide
            ? [GridItem(.adaptive(minimum: 248, maximum: 320), spacing: 18)]
            : [GridItem(.adaptive(minimum: 152, maximum: 192), spacing: 16)]
        let count = wide ? 8 : 18
        LazyVGrid(columns: columns, alignment: .leading, spacing: 26) {
            ForEach(0..<count, id: \.self) { _ in
                VStack(alignment: .leading, spacing: 9) {
                    RoundedRectangle(cornerRadius: 12, style: .continuous)
                        .fill(Color.white.opacity(shimmer ? 0.085 : 0.045))
                        .aspectRatio(wide ? 16.0 / 9.0 : 2.0 / 3.0, contentMode: .fit)
                    RoundedRectangle(cornerRadius: 4, style: .continuous)
                        .fill(Color.white.opacity(shimmer ? 0.07 : 0.035))
                        .frame(height: 12)
                        .frame(maxWidth: 118)
                    RoundedRectangle(cornerRadius: 4, style: .continuous)
                        .fill(Color.white.opacity(0.03))
                        .frame(height: 10)
                        .frame(maxWidth: 74)
                }
            }
        }
        .onAppear {
            guard !reduceMotion else { return }
            withAnimation(.easeInOut(duration: 1.1).repeatForever(autoreverses: true)) {
                shimmer = true
            }
        }
    }
}

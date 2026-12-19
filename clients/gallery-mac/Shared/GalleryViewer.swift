import AppKit
import ImageIO
import SDWebImage

// 原生看图的大图。第二版（2026-11-18）：用户试了第一版说「主要是没有打磨过 动画太油腻拖沓 看图的话像是jhentai那样就挺成熟了」。
// 所以这一版：
// - 动画一律短、不回弹（GalleryMotion），任何动画都不挡操作：按键、点击、滑动来了，没走完的动画直接落定。
// - 多图作品不再一张张翻，进连续阅读（GalleryReader.swift，照 JHenTai，读网页版那份阅读设置）；
//   点左右三分之一翻页、点中间收放工具条；底下是页码和跳页滑杆。
// - 单张图：点图收放工具条，点图外面关掉；左右滑 / 左右键换上一件下一件；捏合缩放，放大后才取原图；下拉关闭。
// 用户 2026-11-16：「要有全屏无缝的感觉 点开也是全屏」「按空格的时候就像是mac的预览一样 可以看大图 然后松了就回去」「没有双击点赞」。

/// 单张图的一页：系统的缩放滚动视图（捏合、平移、回弹都是系统手感），没放大时把滚动交给外面翻页
final class ZoomPage: NSScrollView {
    private final class Canvas: NSView {
        let image = CALayer()
        let image2 = CALayer()          // 双页时并排的另一页
        var onLayout: (() -> Void)?
        override var isFlipped: Bool { true }
        override init(frame: NSRect) {
            super.init(frame: frame)
            wantsLayer = true
            for l in [image, image2] {
                l.contentsGravity = .resizeAspect
                l.actions = ["bounds": NSNull(), "position": NSNull(), "contents": NSNull(), "hidden": NSNull()]
                layer?.addSublayer(l)
            }
            image2.isHidden = true
        }
        required init?(coder: NSCoder) { fatalError() }
        override func layout() { super.layout(); onLayout?() }
    }

    weak var viewer: GalleryViewer?
    private let canvas = Canvas(frame: .zero)
    private var task: Task<Void, Never>?
    private(set) var item: GalleryItem?
    private(set) var pageIndex = 0
    private var aspect: CGFloat = 1        // 高 / 宽
    private var fullLoaded = false
    // 双页（照 JHenTai 的双页阅读）：并排的另一页是第几页、它的比例、放左边还是右边
    private var secondPage: Int?
    private var secondAspect: CGFloat = 1
    private var secondOnLeft = false
    private var secondTask: Task<Void, Never>?
    /// 动图视图（Pixiv ugoira、本机 GIF / 动态 WebP、远程 GIF），自动逐帧播放
    private var animated: SDAnimatedImageView?
    private var lastScale: CGFloat = 2
    private var lastPlayAnimated = true
    private let errorBox = NSView()
    private let errorIcon = NSImageView()
    private let errorLabel = NSTextField(labelWithString: "图片加载失败")
    private lazy var retryButton = CapsuleActionButton("重新加载", symbol: "arrow.clockwise", style: .secondary, height: 30, fontSize: 12.5) { [weak self] in
        self?.retryTapped()
    }

    init() {
        super.init(frame: .zero)
        drawsBackground = false
        hasVerticalScroller = false
        hasHorizontalScroller = false
        allowsMagnification = true
        minMagnification = 1
        maxMagnification = 8
        automaticallyAdjustsContentInsets = false
        documentView = canvas
        canvas.onLayout = { [weak self] in self?.layoutLayers() }

        errorBox.isHidden = true
        errorIcon.imageScaling = .scaleProportionallyDown
        errorBox.addSubview(errorIcon)
        errorLabel.font = .systemFont(ofSize: 13.5, weight: .medium)
        errorLabel.textColor = GalleryTheme.textSecondary
        errorLabel.alignment = .center
        errorBox.addSubview(errorLabel)
        errorBox.addSubview(retryButton)
        addSubview(errorBox)
        applyTheme()

        NotificationCenter.default.addObserver(self, selector: #selector(didEndMagnify), name: NSScrollView.didEndLiveMagnifyNotification, object: self)
    }
    required init?(coder: NSCoder) { fatalError() }
    deinit { NotificationCenter.default.removeObserver(self) }

    /// 单页：图层铺满、等比放进去。双页：两页等高并排，合起来等比放进整页
    private func layoutLayers() {
        let b = canvas.bounds
        guard secondPage != nil, b.width > 0, b.height > 0 else {
            canvas.image.frame = b
            canvas.image2.isHidden = true
            return
        }
        let w1 = 1 / max(0.05, aspect), w2 = 1 / max(0.05, secondAspect)   // 高为 1 时各自的宽
        var h = b.width / (w1 + w2)
        if h > b.height { h = b.height }
        let total = h * (w1 + w2)
        let x = (b.width - total) / 2, y = (b.height - h) / 2
        let first = NSRect(x: secondOnLeft ? x + h * w2 : x, y: y, width: h * w1, height: h)
        let second = NSRect(x: secondOnLeft ? x : x + h * w1, y: y, width: h * w2, height: h)
        canvas.image.frame = first
        canvas.image2.frame = second
        canvas.image2.isHidden = false
    }

    /// 第一页（封面）在这一页里占的那块：点开 / 关掉的过渡飞向它
    func firstPageRect() -> NSRect {
        guard secondPage != nil, !isZoomed else { return fittedRect() }
        layoutLayers()
        return canvas.image.frame
    }

    var image: CGImage? { canvas.image.contents.map { $0 as! CGImage } }
    var isZoomed: Bool { magnification > 1.02 }

    override func layout() {
        super.layout()
        if !isZoomed { canvas.frame = NSRect(origin: .zero, size: bounds.size) }
        animated?.frame = fittedRect()
        let bw: CGFloat = 220, bh: CGFloat = 104
        errorBox.frame = NSRect(x: (bounds.width - bw) / 2, y: (bounds.height - bh) / 2, width: bw, height: bh)
        errorIcon.frame = NSRect(x: (bw - 28) / 2, y: 0, width: 28, height: 28)
        errorLabel.frame = NSRect(x: 0, y: 34, width: bw, height: 22)
        let rw = max(108, retryButton.fittingWidth)
        retryButton.frame = NSRect(x: (bw - rw) / 2, y: 66, width: rw, height: 30)
    }

    func applyTheme() {
        errorIcon.image = NSImage(systemSymbolName: "photo.badge.exclamationmark", accessibilityDescription: nil)?
            .withSymbolConfiguration(.init(pointSize: 22, weight: .light).applying(.init(paletteColors: [GalleryTheme.textMuted])))
        errorLabel.textColor = GalleryTheme.textSecondary
        retryButton.needsDisplay = true
    }

    private func retryTapped() {
        guard let it = item else { return }
        errorBox.isHidden = true
        show(it, page: pageIndex, scale: lastScale, fallback: nil, playAnimated: lastPlayAnimated)
    }

    /// 判断本机文件是否是多帧动图（GIF / 动态 WebP / APNG）
    private static func isAnimatedLocalFile(_ url: URL) -> Bool {
        guard url.isFileURL else { return false }
        let ext = url.pathExtension.lowercased()
        if ext == "gif" { return true }
        guard ext == "webp" || ext == "png" || ext == "apng",
              let src = CGImageSourceCreateWithURL(url as CFURL, nil) else { return false }
        return CGImageSourceGetCount(src) > 1
    }

    private func playAnimatedIfNeeded(_ it: GalleryItem, page: Int) {
        // 1) Pixiv 动图（服务端合成动态 WebP）
        if page == 0, !it.ugoira.isEmpty, let url = GalleryAPI.shared.url(it.ugoira) {
            mountAnimatedRemote(url: url, fallbackURL: nil)
            return
        }
        // 2) 本机 GIF / 动态 WebP / APNG
        if it.source == "local" {
            let fileURL = GalleryAPI.shared.url(it.fullURL(page: page)) ?? URL(fileURLWithPath: it.localSrc)
            if Self.isAnimatedLocalFile(fileURL), let animImg = SDAnimatedImage(contentsOfFile: fileURL.path) {
                let v = SDAnimatedImageView()
                v.imageScaling = .scaleProportionallyUpOrDown
                v.frame = fittedRect()
                v.image = animImg
                canvas.addSubview(v)
                animated = v
                errorBox.isHidden = true
            }
            return
        }
        // 3) 远程 GIF（如拼趣动图）
        let fullPath = it.fullURL(page: page)
        let regPath = it.regularURL(page: page)
        let gifCandidate = [fullPath, regPath].first { raw in
            let clean = raw.components(separatedBy: "?").first ?? raw
            return clean.lowercased().hasSuffix(".gif")
        }
        if let gifCandidate, let url = GalleryAPI.shared.url(gifCandidate) {
            let fallbackURL = GalleryAPI.shared.proxyFallbackURL(for: url)
            mountAnimatedRemote(url: url, fallbackURL: fallbackURL)
        }
    }

    private func mountAnimatedRemote(url: URL, fallbackURL: URL?) {
        let v = SDAnimatedImageView()
        v.imageScaling = .scaleProportionallyUpOrDown
        v.frame = fittedRect()
        canvas.addSubview(v)
        animated = v
        v.sd_setImage(with: url, placeholderImage: nil, options: [.handleCookies, .retryFailed]) { [weak self, weak v] img, _, _, _ in
            if img != nil {
                self?.errorBox.isHidden = true
                return
            }
            guard let v, let fallbackURL else { return }
            v.sd_setImage(with: fallbackURL, placeholderImage: nil, options: [.handleCookies, .retryFailed]) { [weak self] fbImg, _, _, _ in
                if fbImg != nil { self?.errorBox.isHidden = true }
            }
        }
    }

    /// 实测用：动图有几帧、现在播到第几帧
    var ugoiraState: String {
        guard let v = animated else { return "不是动图" }
        guard let img = v.image as? SDAnimatedImage else { return "动图还没到" }
        return "动图 \(img.animatedImageFrameCount) 帧 播到第 \(v.currentFrameIndex) 帧 在播=\(v.player?.isPlaying ?? false)"
    }

    func resetZoom(animated: Bool) {
        guard magnification != 1 else { return }
        if animated {
            NSAnimationContext.runAnimationGroup { $0.duration = GalleryMotion.move; self.animator().magnification = 1 }
        } else {
            magnification = 1
        }
    }

    func zoom(to m: CGFloat, at point: NSPoint) {
        NSAnimationContext.runAnimationGroup({ ctx in
            ctx.duration = GalleryMotion.move
            self.animator().setMagnification(m, centeredAt: self.convert(point, to: canvas))
        }, completionHandler: { [weak self] in self?.loadFullIfNeeded() })
    }

    /// 没放大时图在这一页里占的那块（等比放进整页）
    func fittedRect() -> NSRect {
        let b = bounds.size
        guard b.width > 0, b.height > 0 else { return .zero }
        // 双页时按两页合起来的比例算
        let a = secondPage == nil ? aspect : 1 / (1 / max(0.05, aspect) + 1 / max(0.05, secondAspect))
        var w = b.width, h = w * a
        if h > b.height { h = b.height; w = h / a }
        return NSRect(x: (b.width - w) / 2, y: (b.height - h) / 2, width: w, height: h)
    }

    func clear() {
        task?.cancel(); task = nil
        item = nil
        canvas.image.contents = nil
        errorBox.isHidden = true
        dropSecond()
        magnification = 1
        fullLoaded = false
        dropUgoira()
    }

    private func dropSecond() {
        secondTask?.cancel(); secondTask = nil
        secondPage = nil
        canvas.image2.contents = nil
        canvas.image2.isHidden = true
    }

    /// 双页：pages 是这一摊的一页或两页；rtl 时第一页在右边
    func show(_ it: GalleryItem, pages: [Int], rtl: Bool, scale: CGFloat, fallback: CGImage? = nil) {
        show(it, page: pages.first ?? 0, scale: scale, fallback: fallback)
        guard pages.count > 1 else { return }
        let p = pages[1]
        secondPage = p
        secondOnLeft = rtl
        let base: CGFloat = (it.w > 0 && it.h > 0) ? it.h / it.w : 1.41
        aspect = base
        secondAspect = base
        dropUgoira()
        let reg = it.regularURL(page: p)
        let want = GalleryImages.bucket(max(bounds.width, bounds.height, 600) * scale)
        canvas.image2.contents = GalleryImages.shared.anyCached(reg) ?? GalleryImages.shared.anyCached(it.thumbURL(page: p))
        layoutLayers()
        let key = it.key
        secondTask = Task { @MainActor [weak self] in
            if self?.canvas.image2.contents == nil, let small = await GalleryImages.shared.load(it.thumbURL(page: p), maxPixel: 800),
               let self, self.item?.key == key, self.secondPage == p, self.canvas.image2.contents == nil {
                self.setSecond(small)
            }
            let img = await GalleryImages.shared.load(reg, maxPixel: want)
            guard let self, let img, !Task.isCancelled, self.item?.key == key, self.secondPage == p else { return }
            self.setSecond(img)
        }
    }

    private func setSecond(_ img: CGImage) {
        if img.width > 0 { secondAspect = CGFloat(img.height) / CGFloat(img.width) }
        canvas.image2.contents = img
        layoutLayers()
    }

    private func dropUgoira() {
        animated?.sd_cancelCurrentImageLoad()
        animated?.removeFromSuperview()
        animated = nil
    }

    func setUgoiraActive(_ active: Bool) {
        if active {
            if animated == nil, let it = item { playAnimatedIfNeeded(it, page: pageIndex) }
        } else {
            dropUgoira()
        }
    }

    func show(_ it: GalleryItem, page: Int, scale: CGFloat, fallback: CGImage? = nil, playAnimated: Bool = true) {
        task?.cancel()
        dropSecond()
        item = it
        pageIndex = page
        lastScale = scale
        lastPlayAnimated = playAnimated
        fullLoaded = false
        magnification = 1
        errorBox.isHidden = true
        canvas.frame = NSRect(origin: .zero, size: bounds.size)
        aspect = (it.w > 0 && it.h > 0 && page == 0) ? it.h / it.w : aspect
        dropUgoira()
        if playAnimated { playAnimatedIfNeeded(it, page: page) }
        let reg = it.regularURL(page: page)
        let regFallback = page == 0 ? it.regularFallback : ""
        let regCID = page == 0 ? it.cacheID("r") : ""
        let regLogical = regCID.isEmpty ? reg : regCID
        let thumbCID = page == 0 ? it.cacheID("t") : ""
        let thumbLogical = thumbCID.isEmpty ? it.thumbURL(page: page) : thumbCID
        let want = GalleryImages.bucket(max(bounds.width, bounds.height, 600) * scale)
        // 先用内存里现成的垫上（或网格里已展示的缩略图），大的那档到了直接换，不做淡入
        let under = GalleryImages.shared.cached(regLogical, maxPixel: want)
            ?? GalleryImages.shared.anyCached(regLogical)
            ?? GalleryImages.shared.anyCached(thumbLogical)
            ?? (page == 0 ? (GalleryImages.shared.anyCached(it.thumb) ?? fallback) : nil)
        set(under)
        if GalleryImages.shared.cached(regLogical, maxPixel: want) != nil { return }
        let key = it.key
        if under == nil {
            // 手边没有能垫的（这张在网格里还没露过面）：小图几十 KB、多半已在磁盘缓存里，先垫上，不让画面黑着等大图
            // （用户 2026-11-18：「看图的时候会黑屏一下 非常影响体验」）
            let small = it.thumbURL(page: page)
            let smallFallback = page == 0 ? it.thumbFallback : ""
            Task { @MainActor [weak self] in
                let img = await GalleryImages.shared.load(small, fallback: smallFallback, cacheID: thumbCID, maxPixel: 800)
                guard let self, let img, self.item?.key == key, self.pageIndex == page, self.canvas.image.contents == nil else { return }
                self.set(img)
            }
        }
        task = Task { @MainActor [weak self] in
            let img = await GalleryImages.shared.load(reg, fallback: regFallback, cacheID: regCID, maxPixel: want)
            guard let self, !Task.isCancelled, self.item?.key == key, self.pageIndex == page else { return }
            if let img {
                self.errorBox.isHidden = true
                self.set(img)
            } else if self.canvas.image.contents == nil && self.animated?.image == nil {
                self.errorBox.isHidden = false
            }
        }
    }

    private func set(_ img: CGImage?) {
        if let img, img.width > 0 {
            let a = CGFloat(img.height) / CGFloat(img.width)
            // 始终以实际加载出的像素宽高比为准，避免假尺寸/过期元数据导致放大动画和点击判定裁成正方形
            if abs(a - aspect) > 0.005 { aspect = a }
        }
        canvas.image.contents = img
        layoutLayers()
    }

    /// 放大看细节时才取原图
    func loadFullIfNeeded() {
        guard isZoomed, !fullLoaded, let it = item else { return }
        fullLoaded = true
        let path = it.fullURL(page: pageIndex)
        let fallback = pageIndex == 0 ? it.fullFallback : ""
        let cid = pageIndex == 0 ? it.cacheID("f") : ""
        let page = pageIndex, key = it.key
        Task { @MainActor [weak self] in
            let img = await GalleryImages.shared.load(path, fallback: fallback, cacheID: cid, maxPixel: 0)
            guard let self, let img, self.item?.key == key, self.pageIndex == page else { return }
            self.set(img)
        }
        if let p2 = secondPage {
            Task { @MainActor [weak self] in
                let img = await GalleryImages.shared.load(it.fullURL(page: p2), maxPixel: 0)
                guard let self, let img, self.item?.key == key, self.secondPage == p2 else { return }
                self.setSecond(img)
            }
        }
    }
    @objc private func didEndMagnify() { loadFullIfNeeded() }

    override func scrollWheel(with event: NSEvent) {
        if isZoomed { super.scrollWheel(with: event) } else { viewer?.pageScroll(event) }
    }

    /// 放大后用鼠标拖着看
    func pan(dx: CGFloat, dy: CGFloat) {
        guard isZoomed else { return }
        var o = contentView.bounds.origin
        o.x -= dx / magnification
        o.y -= dy / magnification
        contentView.scroll(to: contentView.constrainBoundsRect(NSRect(origin: o, size: contentView.bounds.size)).origin)
    }
}

final class GalleryViewer: NSView {
    private final class ViewerChromeView: NSView {
        var interactive = true
        override var isFlipped: Bool { true }
        override func hitTest(_ point: NSPoint) -> NSView? {
            guard interactive, !isHidden, alphaValue > 0.05 else { return nil }
            let hit = super.hitTest(point)
            return hit === self ? nil : hit
        }
    }
    private struct Slide: Equatable { var item: Int; var page: Int }
    private struct DrillFrame {
        var list: [GalleryItem]?
        var index: Int
        var page: Int
        var detailShown: Bool
        var detailScrollY: CGFloat
    }
    private enum Axis { case horizontal, vertical }

    private weak var host: GalleryView?
    var topInset: CGFloat { didSet { needsLayout = true } }
    var leadingSafeInset: CGFloat = 0 { didSet { if oldValue != leadingSafeInset { needsLayout = true } } }
    private(set) var hiddenIndex: Int?

    private let backdrop = NSView()
    private let pager = PassthroughView()
    private var pages: [ZoomPage] = [ZoomPage(), ZoomPage(), ZoomPage()]   // 上一张、这一张、下一张
    private var slides: [Slide?] = [nil, nil, nil]
    private var drillStack: [DrillFrame] = []
    private var localItems: [GalleryItem]?
    private let strip = ReaderStrip()
    private var stripOn = false
    private let detailSheet = GalleryDetailSheet(frame: .zero)
    private var detailShown = false
    private var detailProgress: CGFloat = 0
    private var detailPulling = false
    private var detailPullY: CGFloat = 0
    private var detailLastDY: CGFloat = 0
    private let hero = CALayer()
    private let heroHost = PassthroughView()   // 过渡用的那张图单独放在最上面一层视图里
    private let chrome = ViewerChromeView()
    private let backCap = GlassCapsule()
    private var backButton: BarButton!
    private let gridBackCap = GlassCapsule()
    private var gridBackButton: BarButton!
    private let titleCap = GlassCapsule()
    private let toolCap = GlassCapsule()
    private let pageCap = GlassCapsule(radius: 16)
    private let filmstrip = ReaderFilmstrip(frame: .zero)
    private let titleLabel = NSTextField(labelWithString: "")
    private let pageLabel = NSTextField(labelWithString: "")
    private let pageSlider = CapsuleProgressSlider(frame: .zero)
    private var wallpaperButton: BarButton!
    private var infoButton: BarButton!
    private var relatedButton: BarButton!
    private var favButton: BarButton!
    private var restoreButton: BarButton!
    private static let pageGap: CGFloat = 28

    private var offset: CGFloat = 0          // 换图时整排跟着手指的位移
    private var dismissY: CGFloat = 0        // 下拉关闭时这一张跟着手指的位移
    private var dragX: CGFloat = 0, dragY: CGFloat = 0, lastDX: CGFloat = 0, lastDY: CGFloat = 0
    private var axis: Axis?
    private var gesturing = false
    private var closing = false
    private var chromeShown = false
    private var chromeTimer: Timer?
    private var lastWheel: TimeInterval = 0
    private var mouseDownAt = NSPoint.zero
    private var dragged = false
    // 没走完的动画：有新操作进来就直接落定
    private var pendingStep: (() -> Void)?
    private var pendingHero: (() -> Void)?
    private var animToken = 0
    private var autoTimer: Timer?            // 自动翻页（照 JHenTai 的自动模式，按 A 开关）

    init(frame: NSRect, topInset: CGFloat, leadingSafeInset: CGFloat = 0, start: Int, host: GalleryView) {
        self.topInset = topInset
        self.leadingSafeInset = leadingSafeInset
        self.host = host
        super.init(frame: frame)
        wantsLayer = true
        backdrop.wantsLayer = true
        backdrop.layer?.backgroundColor = GalleryTheme.viewerBackdrop.cgColor
        backdrop.alphaValue = 0
        addSubview(backdrop)
        pager.wantsLayer = true
        addSubview(pager)
        for p in pages { p.viewer = self; pager.addSubview(p) }
        strip.viewer = self
        strip.isHidden = true
        strip.onPage = { [weak self] _ in self?.syncPageBar() }
        pager.addSubview(strip)
        slides[1] = Slide(item: start, page: 0)

        detailSheet.isHidden = true
        detailSheet.onPullDown = { [weak self] e, began in self?.handleDetailPullDown(e, began: began) }
        detailSheet.onDismissTap = { [weak self] in self?.closeDetail() }
        detailSheet.onSearchTag = { [weak self] tag, src, exact in self?.host?.searchTag(tag, source: src, exact: exact) }
        detailSheet.onCopyTag = { [weak self] tag in
            NSPasteboard.general.clearContents()
            NSPasteboard.general.setString(tag, forType: .string)
            self?.host?.toast("已拷贝标签「\(tag)」")
        }
        detailSheet.onMuteTag = { [weak self] tag in self?.host?.muteTagFromDetail(tag) }
        detailSheet.onOpenAuthor = { [weak self] id, name, avatar, followed in
            self?.host?.openAuthor(id: id, name: name, avatar: avatar, followed: followed)
        }
        detailSheet.onToggleFollow = { [weak self] id, name, wasFollowed, done in
            self?.host?.toggleFollowAuthor(authorID: id, name: name, currentlyFollowed: wasFollowed, completion: done)
        }
        detailSheet.onOpenRelatedInGrid = { [weak self] it in self?.host?.showRelated(of: it) }
        detailSheet.onDrill = { [weak self] list, idx in self?.drillInto(list: list, index: idx) }
        detailSheet.onContextItem = { [weak self] it, e in
            guard let self, let host = self.host else { return }
            let menu = host.itemMenu(for: it, page: 0, gridIndex: nil)
            if !menu.items.isEmpty { NSMenu.popUpContextMenu(menu, with: e, for: self) }
        }
        addSubview(detailSheet)

        hero.masksToBounds = true
        hero.cornerCurve = .continuous
        hero.contentsGravity = .resizeAspectFill
        hero.isHidden = true
        hero.actions = ["position": NSNull(), "bounds": NSNull(), "cornerRadius": NSNull(), "contents": NSNull(), "hidden": NSNull()]
        chrome.alphaValue = 0
        chrome.interactive = false
        chrome.isHidden = true
        addSubview(chrome)
        filmstrip.onActivity = { [weak self] in self?.showChrome() }
        backButton = BarButton("返回", symbol: "chevron.left", showsTitleWithSymbol: true) { [weak self] in self?.goBack() }
        backCap.addSubview(backButton)
        chrome.addSubview(backCap)
        gridBackButton = BarButton("回网格") { [weak self] in self?.close() }
        gridBackCap.addSubview(gridBackButton)
        gridBackCap.isHidden = true
        chrome.addSubview(gridBackCap)
        titleLabel.lineBreakMode = .byTruncatingTail
        titleLabel.maximumNumberOfLines = 1
        titleCap.addSubview(titleLabel)
        chrome.addSubview(titleCap)
        wallpaperButton = BarButton("设为桌面壁纸 (W)", symbol: "desktopcomputer") { [weak self] in
            guard let self, let it = self.itemAt(self.current.item) else { return }
            self.host?.setAsWallpaper(item: it, page: self.currentPage)
        }
        toolCap.addSubview(wallpaperButton)
        favButton = BarButton("收藏 (F)", symbol: "heart") { [weak self] in self?.favCurrent(at: nil) }
        toolCap.addSubview(favButton)
        relatedButton = BarButton("相似作品 (R)", symbol: "sparkles") { [weak self] in self?.openDetail(scrollToRelated: true) }
        toolCap.addSubview(relatedButton)
        infoButton = BarButton("详情 (I)", symbol: "info.circle") { [weak self] in self?.toggleDetail(scrollToRelated: false) }
        toolCap.addSubview(infoButton)
        restoreButton = BarButton("恢复", symbol: "arrow.uturn.backward") { [weak self] in
            guard let self, self.localItems == nil else { return }
            self.host?.deleteItem(self.current.item)
        }
        restoreButton.isHidden = true
        toolCap.addSubview(restoreButton)
        toolCap.addSubview(BarButton("更多 (M)", symbol: "ellipsis") { [weak self] in self?.showMore() })
        chrome.addSubview(toolCap)

        pageLabel.font = .monospacedDigitSystemFont(ofSize: 12, weight: .semibold)
        pageLabel.textColor = GalleryTheme.textPrimary
        pageLabel.alignment = .right
        pageCap.addSubview(pageLabel)
        pageSlider.onValueChanged = { [weak self] val in
            self?.goToPage(Int(val.rounded()) - 1)
        }
        pageCap.addSubview(pageSlider)
        filmstrip.onSelect = { [weak self] p in self?.goToPage(p) }
        pageCap.addSubview(filmstrip)
        pageCap.isHidden = true
        chrome.addSubview(pageCap)

        // 点开 / 关掉时飞的那张图。之前直接挂在本视图的图层上，结果被系统排到了黑色底板的图层下面：
        // 点开的那 0.2 秒整屏只剩黑底，看不到图（用户 2026-11-18 两次说「点开的时候还是黑」）。放进最上面的一层视图里，顺序就定死了。
        heroHost.wantsLayer = true
        addSubview(heroHost)
        heroHost.layer?.addSublayer(hero)
    }
    required init?(coder: NSCoder) { fatalError() }
    deinit { chromeTimer?.invalidate(); autoTimer?.invalidate() }

    override var isFlipped: Bool { true }
    override var acceptsFirstResponder: Bool { true }
    private var scale: CGFloat { window?.backingScaleFactor ?? 2 }
    private var current: Slide { slides[1]! }
    private var prefs: GalleryPrefs { host?.viewerPrefs ?? GalleryPrefs() }
    private func itemAt(_ i: Int) -> GalleryItem? {
        if let list = localItems { return (i >= 0 && i < list.count) ? list[i] : nil }
        return host?.viewerItem(i)
    }
    var currentDisplayedItem: GalleryItem? { itemAt(current.item) }
    private func isStrip(_ i: Int) -> Bool { itemAt(i).map(prefs.readsAsStrip) ?? false }
    /// 这件作品在「一页页翻」里算几页：连续阅读的整件算一页
    /// 双页时一摊（一页或两页）算一页
    private func slideCount(_ it: GalleryItem) -> Int {
        prefs.readsAsStrip(it) ? 1 : (prefs.readsAsDouble(it) ? prefs.spreads(it).count : it.pageCount)
    }
    /// 这一张幻灯是作品的哪几页
    private func pagesOf(_ s: Slide) -> [Int] {
        guard let it = itemAt(s.item), prefs.readsAsDouble(it) else { return [s.page] }
        let sp = prefs.spreads(it)
        return s.page < sp.count ? sp[s.page] : [0]
    }
    private var currentPage: Int { stripOn ? strip.current : (pagesOf(current).first ?? 0) }
    private var zoomed: Bool { stripOn ? strip.isZoomed : pages[1].isZoomed }

    private var useSideDrawer: Bool { bounds.width >= 1060 }
    private var sideDrawerWidth: CGFloat { min(440, max(360, floor(bounds.width * 0.36))) }

    // MARK: 排版

    override func layout() {
        super.layout()
        backdrop.frame = bounds
        pager.frame = bounds
        layoutPages()
        layoutDetail()
        chrome.frame = bounds
        heroHost.frame = bounds
        let y = topInset + 8, h: CGFloat = 36
        let leftStart: CGFloat = topInset < 16 ? max(16, leadingSafeInset + 8) : 16
        let bw = backButton.fittingWidth
        let backCapW = bw + 8
        backCap.frame = NSRect(x: leftStart, y: y, width: backCapW, height: h)
        backButton.frame = NSRect(x: 4, y: 4, width: bw, height: 28)
        let showGridBtn = !drillStack.isEmpty
        gridBackCap.isHidden = !showGridBtn
        var leftEdge = backCap.frame.maxX
        if showGridBtn {
            let gw = gridBackButton.fittingWidth
            gridBackCap.frame = NSRect(x: backCap.frame.maxX + 8, y: y, width: gw + 8, height: h)
            gridBackButton.frame = NSRect(x: 4, y: 4, width: gw, height: 28)
            leftEdge = gridBackCap.frame.maxX
        }
        let tools = toolCap.subviews.compactMap { $0 as? BarButton }.filter { !$0.isHidden }
        let tw = CGFloat(tools.count) * 32 + 8
        toolCap.frame = NSRect(x: bounds.width - 16 - tw, y: y, width: tw, height: h)
        for (i, b) in tools.enumerated() { b.frame = NSRect(x: 4 + CGFloat(i) * 32, y: 4, width: 30, height: 28) }
        titleLabel.sizeToFit()
        // 固定安全对称边距，确保工具条显隐或按钮数量变化时标题胶囊居中稳定不乱跳
        let symmetricReserve = max(leftEdge + 14, tw + 30)
        let maxTitleW = max(0, bounds.width - 2 * symmetricReserve - 32)
        let lw = min(titleLabel.frame.width, maxTitleW)
        titleCap.isHidden = titleLabel.attributedStringValue.length == 0 || lw < 40
        let capW = lw + 32
        titleCap.frame = NSRect(x: floor((bounds.width - capW) / 2), y: y, width: capW, height: h)
        titleLabel.frame = NSRect(x: 16, y: floor((h - titleLabel.frame.height) / 2), width: lw, height: titleLabel.frame.height)
        // 底下：缩略图条 + 页码和极细单色胶囊跳页滑杆
        let pw = min(680, bounds.width - 48)
        let ph = ReaderFilmstrip.height + 8 + 32
        let centerCanvasX = useSideDrawer ? (bounds.width - detailProgress * sideDrawerWidth) / 2 : bounds.width / 2
        pageCap.frame = NSRect(x: floor(centerCanvasX - pw / 2), y: bounds.height - ph - 16, width: pw, height: ph)
        filmstrip.frame = NSRect(x: 4, y: 6, width: pw - 8, height: ReaderFilmstrip.height)
        let ry = ReaderFilmstrip.height + 8
        pageLabel.frame = NSRect(x: 12, y: ry + 6, width: 64, height: 16)
        pageSlider.frame = NSRect(x: 84, y: ry + 4, width: pw - 84 - 16, height: 20)
    }

    private func layoutPages() {
        let step = bounds.width + Self.pageGap
        let sideShift: CGFloat = useSideDrawer ? (-detailProgress * sideDrawerWidth * 0.5) : 0
        let lift: CGFloat = useSideDrawer ? 0 : (-detailProgress * min(140, bounds.height * 0.18))
        for (k, p) in pages.enumerated() {
            p.frame = bounds.offsetBy(dx: CGFloat(k - 1) * step + offset + (k == 1 ? sideShift : 0), dy: k == 1 ? (dismissY + lift) : 0)
        }
        strip.frame = bounds.offsetBy(dx: offset + sideShift, dy: dismissY + lift)
    }

    private func layoutDetail() {
        let sideMode = useSideDrawer
        detailSheet.isSideDrawer = sideMode
        let openTop = topInset + 54
        if sideMode {
            let drawerW = sideDrawerWidth
            let drawerH = max(240, bounds.height - openTop - 12)
            let drawerX = bounds.width - detailProgress * drawerW
            detailSheet.isHidden = detailProgress <= 0.001
            detailSheet.frame = NSRect(x: drawerX, y: openTop, width: drawerW, height: drawerH)
            if pendingHero == nil, !closing {
                pager.alphaValue = 1
            }
        } else {
            let sheetH = max(240, bounds.height - openTop)
            let sheetY = bounds.height - detailProgress * sheetH
            detailSheet.isHidden = detailProgress <= 0.001
            detailSheet.frame = NSRect(x: 0, y: sheetY, width: bounds.width, height: sheetH)
            if pendingHero == nil, !closing {
                pager.alphaValue = 1 - detailProgress * 0.56
            }
        }
    }

    // MARK: 排哪一张

    private func nextSlide(_ s: Slide) -> Slide? {
        guard let it = itemAt(s.item) else { return nil }
        if s.page + 1 < slideCount(it) { return Slide(item: s.item, page: s.page + 1) }
        return itemAt(s.item + 1) != nil ? Slide(item: s.item + 1, page: 0) : nil
    }
    private func prevSlide(_ s: Slide) -> Slide? {
        if s.page > 0 { return Slide(item: s.item, page: s.page - 1) }
        guard let it = itemAt(s.item - 1) else { return nil }
        return Slide(item: s.item - 1, page: slideCount(it) - 1)
    }

    private func fill(_ k: Int) {
        guard let s = slides[k], let it = itemAt(s.item) else { pages[k].clear(); return }
        let fallback = (s.page == 0 && localItems == nil) ? host?.viewerTileImage(s.item) : nil
        let isCenter = (k == 1)
        if prefs.readsAsDouble(it) { pages[k].show(it, pages: pagesOf(s), rtl: prefs.readerMode == "double_rtl", scale: scale, fallback: fallback) }
        else { pages[k].show(it, page: s.page, scale: scale, fallback: fallback, playAnimated: isCenter) }
    }

    private func loadAround() {
        slides[0] = prevSlide(current)
        slides[2] = nextSlide(current)
        pages[0].setUgoiraActive(false)
        pages[2].setUgoiraActive(false)
        pages[1].setUgoiraActive(true)
        fill(0); fill(2)
        // 回翻上一部多图作品尾页时提前预热末页小图，不露黑底
        if let prev = slides[0], let pit = itemAt(prev.item), pit.pageCount > 1 {
            let lastIdx = max(0, pit.pageCount - 1)
            GalleryImages.shared.warm(pit.thumbURL(page: lastIdx))
            GalleryImages.shared.warm(pit.regularURL(page: lastIdx))
        }
        // 再往后两张先把数据拉下来
        var s = slides[2]
        for _ in 0..<2 {
            guard let cur = s, let n = nextSlide(cur), let it = itemAt(n.item) else { break }
            GalleryImages.shared.warm(it.regularURL(page: pagesOf(n).first ?? 0))
            s = n
        }
    }

    func dataDidGrow() {
        guard localItems == nil else { return }
        if slides[2] == nil { slides[2] = nextSlide(current); fill(2) }
    }

    /// 当前这件是多图连续阅读就换上阅读条，否则是普通的一页
    private func syncStrip(startAtEnd: Bool = false) {
        guard let it = itemAt(current.item), prefs.readsAsStrip(it) else {
            if stripOn { strip.clear(); strip.isHidden = true; stripOn = false }
            pages[1].isHidden = false
            return
        }
        stripOn = true
        strip.frame = bounds
        strip.isHidden = false
        pages[1].isHidden = true
        // 这一页刚才已经显示着第一页了，交给阅读条垫着；若尚未解码则回退取网格里已显示的缩略图，换过去的那一下不黑
        let first = (pages[1].item?.key == it.key ? pages[1].image : nil) ?? (localItems == nil ? host?.viewerTileImage(current.item) : nil)
        strip.show(it, prefs: prefs, page: startAtEnd ? it.pageCount - 1 : 0, scale: scale, firstPage: first)
    }

    func applyTheme() {
        backdrop.layer?.backgroundColor = GalleryTheme.viewerBackdrop.cgColor
        pageLabel.textColor = GalleryTheme.textPrimary
        pageSlider.needsDisplay = true
        pages.forEach { $0.applyTheme() }
        strip.applyTheme()
        for cap in [backCap, gridBackCap, titleCap, toolCap, pageCap] {
            cap.applyTheme()
            for b in cap.subviews.compactMap({ $0 as? BarButton }) { b.needsDisplay = true }
        }
        detailSheet.applyTheme()
        syncChrome()
    }

    private func syncChrome() {
        guard let it = itemAt(current.item) else { return }
        backButton.symbol = "chevron.left"
        backButton.showsTitleWithSymbol = true
        if drillStack.isEmpty {
            backButton.title = "返回"
            backButton.toolTip = detailShown ? "收起详情" : "返回"
        } else {
            backButton.title = "上一张 (\(drillStack.count))"
            backButton.toolTip = "返回上一张作品（Esc）"
        }
        backButton.needsDisplay = true
        let s = NSMutableAttributedString()
        let name = it.title.isEmpty ? (it.source == "mine" ? "我的图" : "无题") : it.title
        s.append(NSAttributedString(string: name, attributes: [.font: NSFont.systemFont(ofSize: 13, weight: .semibold), .foregroundColor: GalleryTheme.textPrimary, .kern: -0.1]))
        if !it.author.isEmpty {
            s.append(NSAttributedString(string: "　" + it.author, attributes: [.font: NSFont.systemFont(ofSize: 12, weight: .medium), .foregroundColor: GalleryTheme.textSecondary]))
        }
        titleLabel.attributedStringValue = s
        let canWallpaper = (host?.chromeMode == .standalone) || !it.isRemote
        wallpaperButton.isHidden = !canWallpaper
        wallpaperButton.needsDisplay = true
        infoButton.isOn = detailShown
        relatedButton.isHidden = !it.isRemote
        favButton.isHidden = !it.isRemote
        favButton.symbol = it.faved ? "heart.fill" : "heart"
        favButton.tint = it.faved ? GalleryTheme.rose : nil
        favButton.needsDisplay = true
        let inTrash = (!it.isRemote && localItems == nil) ? (host?.isInTrash(it) ?? false) : false
        restoreButton.isHidden = !inTrash
        restoreButton.needsDisplay = true
        pageCap.isHidden = (!useSideDrawer && detailShown) || it.pageCount < 2
        pageSlider.minValue = 1
        pageSlider.maxValue = Double(max(2, it.pageCount))
        syncPageBar()
        if detailShown { detailSheet.show(item: it, prefs: prefs, scrollToRelated: false) }
        needsLayout = true
    }

    private func syncPageBar() {
        guard let it = itemAt(current.item), it.pageCount > 1 else { return }
        let shown = stripOn ? [strip.current] : pagesOf(current)
        pageLabel.stringValue = shown.count > 1 ? "\(shown[0] + 1)–\(shown[1] + 1) / \(it.pageCount)" : "\(currentPage + 1) / \(it.pageCount)"
        pageSlider.doubleValue = Double(currentPage + 1)
        filmstrip.show(it, page: currentPage)
    }

    private func sliderMoved() {
        goToPage(Int(pageSlider.doubleValue.rounded()) - 1)
    }

    /// 滑杆、缩略图条：直接跳到这件作品的第几页
    private func goToPage(_ page: Int) {
        guard let it = itemAt(current.item) else { return }
        let p = min(it.pageCount - 1, max(0, page))
        if stripOn {
            if p != strip.current { strip.scrollToPage(p, animated: false) }
        } else if !pagesOf(current).contains(p) {
            settleNow()
            // 双页时跳到含这一页的那一摊
            let slide = prefs.readsAsDouble(it) ? (prefs.spreads(it).firstIndex { $0.contains(p) } ?? 0) : p
            slides[1] = Slide(item: current.item, page: slide)
            fill(1)
            loadAround()
        }
        syncPageBar()
        showChrome()
    }

    // MARK: 详情抽屉与图内下钻栈

    func syncFollow(authorID: String, followed: Bool) {
        if var list = localItems {
            for i in list.indices where list[i].authorID == authorID { list[i].authorFollowed = followed }
            localItems = list
        }
        for i in drillStack.indices {
            if var list = drillStack[i].list {
                for j in list.indices where list[j].authorID == authorID { list[j].authorFollowed = followed }
                drillStack[i].list = list
            }
        }
        detailSheet.syncFollow(authorID: authorID, followed: followed)
    }

    func syncFav(itemKey: String, faved: Bool) {
        if var list = localItems {
            for i in list.indices where list[i].key == itemKey { list[i].faved = faved }
            localItems = list
        }
        for i in drillStack.indices {
            if var list = drillStack[i].list {
                for j in list.indices where list[j].key == itemKey { list[j].faved = faved }
                drillStack[i].list = list
            }
        }
        detailSheet.syncFav(itemKey: itemKey, faved: faved)
        syncChrome()
    }

    private func toggleDetail(scrollToRelated: Bool) {
        if detailShown && !scrollToRelated { closeDetail() }
        else { openDetail(scrollToRelated: scrollToRelated) }
    }

    private func openDetail(scrollToRelated: Bool, animated: Bool = true) {
        guard !closing, let it = itemAt(current.item) else { return }
        settleNow()
        detailShown = true
        detailSheet.show(item: it, prefs: prefs, scrollToRelated: scrollToRelated)
        animateDetail(to: 1, animated: animated)
        syncChrome()
        showChrome()
    }

    private func closeDetail(animated: Bool = true) {
        guard detailShown || detailProgress > 0.001 else { return }
        detailShown = false
        animateDetail(to: 0, animated: animated)
        syncChrome()
        showChrome()
        window?.makeFirstResponder(self)
    }

    private func animateDetail(to target: CGFloat, animated: Bool) {
        let dur = (!animated || NSWorkspace.shared.accessibilityDisplayShouldReduceMotion) ? 0 : GalleryMotion.hero
        if dur == 0 {
            detailProgress = target
            dismissY = 0
            layoutPages()
            layoutDetail()
            return
        }
        detailSheet.isHidden = false
        NSAnimationContext.runAnimationGroup({ ctx in
            ctx.duration = dur
            ctx.timingFunction = GalleryMotion.ease
            ctx.allowsImplicitAnimation = true
            self.detailProgress = target
            self.dismissY = 0
            self.layoutPages()
            self.layoutDetail()
        }, completionHandler: { [weak self] in
            if let self, self.detailProgress <= 0.001 { self.detailSheet.isHidden = true }
        })
    }

    private func handleDetailPullDown(_ e: NSEvent, began: Bool) {
        guard detailShown, !closing else { return }
        if e.phase == [] && e.momentumPhase == [] {
            closeDetail()
            return
        }
        if e.momentumPhase != [] {
            if detailPulling { finishDetailPull(cancelled: false) }
            return
        }
        if began || e.phase.contains(.began) {
            detailPulling = true
            detailPullY = 0
            detailLastDY = 0
        }
        if e.phase.contains(.ended) || e.phase.contains(.cancelled) {
            if detailPulling { finishDetailPull(cancelled: e.phase.contains(.cancelled)) }
            return
        }
        guard detailPulling else { return }
        detailPullY = max(0, detailPullY + e.scrollingDeltaY)
        detailLastDY = e.scrollingDeltaY
        detailProgress = min(1, max(0, 1 - detailPullY / 260))
        layoutPages()
        layoutDetail()
    }

    private func finishDetailPull(cancelled: Bool) {
        detailPulling = false
        let y = detailPullY, dy = detailLastDY
        detailPullY = 0; detailLastDY = 0
        if !cancelled && (y > 72 || (y > 24 && dy > 5)) {
            closeDetail(animated: true)
        } else {
            animateDetail(to: 1, animated: true)
        }
    }

    private func drillInto(list: [GalleryItem], index: Int) {
        guard !closing, index >= 0, index < list.count else { return }
        settleNow()
        let frame = DrillFrame(list: localItems, index: current.item, page: currentPage, detailShown: detailShown, detailScrollY: detailSheet.scrollY)
        drillStack.append(frame)
        localItems = list
        detailShown = false
        detailProgress = 0
        offset = 0
        dismissY = 0
        pages[1].resetZoom(animated: false)
        slides = [nil, Slide(item: index, page: 0), nil]
        fill(1)
        loadAround()
        syncStrip()
        layoutPages()
        layoutDetail()
        syncChrome()
        showChrome()
        window?.makeFirstResponder(self)
        host?.reportState()
    }

    private func popDrill() {
        guard let frame = drillStack.popLast() else { close(); return }
        settleNow()
        localItems = frame.list
        offset = 0
        dismissY = 0
        pages[1].resetZoom(animated: false)
        slides = [nil, Slide(item: frame.index, page: 0), nil]
        fill(1)
        loadAround()
        syncStrip()
        if frame.page > 0 { goToPage(frame.page) }
        if frame.detailShown, let it = itemAt(frame.index) {
            detailShown = true
            detailProgress = 1
            detailSheet.show(item: it, prefs: prefs, scrollToRelated: false)
            detailSheet.layoutSubtreeIfNeeded()
            detailSheet.setScrollY(frame.detailScrollY, animated: false)
        } else {
            detailShown = false
            detailProgress = 0
        }
        layoutPages()
        layoutDetail()
        syncChrome()
        showChrome()
        window?.makeFirstResponder(self)
        if localItems == nil { host?.viewerDidMove(to: current.item) } else { host?.reportState() }
    }

    private func goBack() {
        if detailShown { closeDetail(); return }
        if !drillStack.isEmpty { popDrill(); return }
        close()
    }

    // MARK: 进出

    func present() {
        layoutSubtreeIfNeeded()
        fill(1)
        loadAround()
        syncStrip()
        syncChrome()
        let img = (stripOn ? strip.image(at: 0) : pages[1].image) ?? host?.viewerTileImage(current.item)
        let to: NSRect
        if stripOn {
            to = strip.pageRect(0) ?? bounds
        } else if let img, img.width > 0, secondPageRectNeeded() == false {
            let b = bounds.size
            let a = CGFloat(img.height) / CGFloat(img.width)
            var w = b.width, h = w * a
            if h > b.height { h = b.height; w = h / a }
            to = NSRect(x: (b.width - w) / 2, y: (b.height - h) / 2, width: w, height: h)
        } else {
            to = pages[1].firstPageRect()
        }
        guard let host, let from = host.viewerTileFrame(current.item, reveal: false), let img else {
            backdrop.alphaValue = 1
            showChrome()
            return
        }
        pager.alphaValue = 0
        hiddenIndex = current.item
        host.viewerSetTileHidden(current.item, hidden: true)
        runHero(image: img, from: from, to: to, fromRadius: GalleryTheme.tileRadius, toRadius: 0, backdropTo: 1) { [weak self] in
            guard let self else { return }
            self.pager.alphaValue = 1
            self.pager.displayIfNeeded()
            host.viewerSetTileHidden(self.hiddenIndex, hidden: false)
            self.hiddenIndex = nil
            self.showChrome()
            // 过渡用的那张多留两帧，等底下真正那一页画出来了再撤，中间不露黑底
            let token = self.animToken
            DispatchQueue.main.async { [weak self] in DispatchQueue.main.async { [weak self] in
                if let self, self.animToken == token { self.hero.isHidden = true }
            } }
        }
    }

    private func secondPageRectNeeded() -> Bool {
        guard let it = itemAt(current.item) else { return false }
        return prefs.readsAsDouble(it)
    }

    /// 删图时直接轻淡关闭（仅当列表被删空或清空回收站时使用）
    func closeImmediate() {
        guard !closing, let host else { return }
        settleNow()
        closing = true
        detailSheet.reset()
        autoTimer?.invalidate(); autoTimer = nil
        chromeTimer?.invalidate()
        chrome.alphaValue = 0
        hero.isHidden = true
        NSAnimationContext.runAnimationGroup { ctx in
            ctx.duration = GalleryMotion.quick
            self.animator().alphaValue = 0
        }
        DispatchQueue.main.asyncAfter(deadline: .now() + GalleryMotion.quick) { host.viewerDidClose() }
    }

    /// 列表删掉某一张后保持在全屏大图内：删的是当前这张就直接切下一张（末尾则切上一张），删空才关闭
    func handleItemRemoved(at removedIndex: Int, remainingCount: Int) {
        guard !closing, localItems == nil else { return }
        settleNow()
        guard remainingCount > 0 else {
            closeImmediate()
            return
        }
        if current.item > removedIndex {
            slides[1] = Slide(item: current.item - 1, page: current.page)
            loadAround()
            host?.viewerDidMove(to: current.item)
            return
        }
        if current.item < removedIndex {
            loadAround()
            return
        }
        let nextIdx = min(removedIndex, remainingCount - 1)
        offset = 0
        dismissY = 0
        pages[1].resetZoom(animated: false)
        slides[1] = Slide(item: nextIdx, page: 0)
        fill(1)
        loadAround()
        syncStrip()
        syncChrome()
        layoutPages()
        let target: NSView = stripOn ? strip : pages[1]
        target.alphaValue = 0
        let dur = NSWorkspace.shared.accessibilityDisplayShouldReduceMotion ? 0 : GalleryMotion.quick
        NSAnimationContext.runAnimationGroup { ctx in
            ctx.duration = dur
            ctx.timingFunction = GalleryMotion.ease
            target.animator().alphaValue = 1
        }
        window?.makeFirstResponder(self)
        host?.viewerDidMove(to: nextIdx)
    }

    /// 同步立即关闭大图（切换来源、菜单重载等需要立刻释放并避免底层数据竞态的场景）
    func closeSync() {
        guard !closing, let host else { return }
        settleNow()
        closing = true
        detailSheet.reset()
        detailSheet.isHidden = true
        autoTimer?.invalidate(); autoTimer = nil
        chromeTimer?.invalidate()
        host.viewerSetTileHidden(hiddenIndex, hidden: false)
        hiddenIndex = nil
        host.viewerDidClose()
    }

    func close() {
        guard !closing, let host else { return }
        settleNow()
        closing = true
        detailSheet.reset()
        detailSheet.isHidden = true
        autoTimer?.invalidate(); autoTimer = nil
        chromeTimer?.invalidate()
        chrome.alphaValue = 0
        var from: NSRect, img: CGImage?, onFirst: Bool
        if stripOn {
            from = (strip.pageRect(0) ?? bounds).offsetBy(dx: 0, dy: dismissY)
            img = strip.image(at: 0)
            onFirst = strip.current == 0 && !strip.isZoomed && from.intersects(bounds)
        } else {
            from = pages[1].isZoomed ? bounds : pages[1].firstPageRect().offsetBy(dx: 0, dy: dismissY)
            img = pages[1].image
            onFirst = current.page == 0
        }
        // 翻到后面几页、展开了详情或已下钻到相似列表时格子里不是这一张，直接淡掉
        if localItems == nil, !detailShown, onFirst, let img, let to = host.viewerTileFrame(current.item, reveal: true) {
            hiddenIndex = current.item
            host.viewerSetTileHidden(current.item, hidden: true)
            pager.alphaValue = 0
            runHero(image: img, from: from, to: to, fromRadius: 0, toRadius: GalleryTheme.tileRadius, backdropTo: 0) { [weak self] in
                host.viewerSetTileHidden(self?.hiddenIndex, hidden: false)
                host.viewerDidClose()
            }
        } else {
            NSAnimationContext.runAnimationGroup { ctx in
                ctx.duration = GalleryMotion.quick
                self.animator().alphaValue = 0
            }
            DispatchQueue.main.asyncAfter(deadline: .now() + GalleryMotion.quick) { host.viewerDidClose() }
        }
    }

    private func runHero(image: CGImage, from: NSRect, to: NSRect, fromRadius: CGFloat, toRadius: CGFloat, backdropTo: CGFloat,
                         done: @escaping () -> Void) {
        animToken += 1
        let token = animToken
        pendingHero = done
        hero.contents = image
        hero.frame = to
        hero.cornerRadius = toRadius
        hero.isHidden = false
        // 收尾按时间落定，不等系统的动画回调：窗口被别的窗口挡住时系统会停动画，回调迟迟不来
        DispatchQueue.main.asyncAfter(deadline: .now() + GalleryMotion.hero) { [weak self] in
            guard let self, self.animToken == token, let f = self.pendingHero else { return }
            self.pendingHero = nil
            f()
        }
        CATransaction.begin()
        CATransaction.setAnimationDuration(GalleryMotion.hero)
        CATransaction.setAnimationTimingFunction(GalleryMotion.ease)
        func tween(_ key: String, _ a: Any, _ b: Any) {
            let t = CABasicAnimation(keyPath: key)
            t.fromValue = a; t.toValue = b
            hero.add(t, forKey: key)
        }
        tween("position", NSValue(point: NSPoint(x: from.midX, y: from.midY)), NSValue(point: NSPoint(x: to.midX, y: to.midY)))
        tween("bounds", NSValue(rect: NSRect(origin: .zero, size: from.size)), NSValue(rect: NSRect(origin: .zero, size: to.size)))
        tween("cornerRadius", fromRadius, toRadius)
        CATransaction.commit()
        NSAnimationContext.runAnimationGroup { ctx in
            ctx.duration = GalleryMotion.move
            backdrop.animator().alphaValue = backdropTo
        }
    }

    /// 有新操作进来：没走完的点开、翻页动画直接落定，不让人等
    private func settleNow() {
        if let f = pendingHero {
            pendingHero = nil
            animToken += 1
            hero.removeAllAnimations()
            backdrop.alphaValue = 1
            f()
            hero.isHidden = true
        }
        if let f = pendingStep {
            pendingStep = nil
            animToken += 1
            for p in pages { p.layer?.removeAllAnimations() }
            f()
        }
    }

    // MARK: 工具条显隐（不动 2.5 秒淡出，鼠标一动回来）

    private func showChrome() {
        guard !closing else { return }
        if !chromeShown || chrome.isHidden {
            chromeShown = true
            chrome.isHidden = false
            chrome.interactive = true
            let dur = NSWorkspace.shared.accessibilityDisplayShouldReduceMotion ? 0 : GalleryMotion.quick
            NSAnimationContext.runAnimationGroup { $0.duration = dur; chrome.animator().alphaValue = 1 }
        }
        chromeTimer?.invalidate()
        guard !detailShown else { return }
        chromeTimer = Timer.scheduledTimer(withTimeInterval: 2.5, repeats: false) { [weak self] _ in self?.hideChrome() }
    }
    private func hideChrome() {
        chromeTimer?.invalidate()
        guard chromeShown, !detailShown else { return }
        chromeShown = false
        chrome.interactive = false
        let dur = NSWorkspace.shared.accessibilityDisplayShouldReduceMotion ? 0 : GalleryMotion.move
        NSAnimationContext.runAnimationGroup({ $0.duration = dur; chrome.animator().alphaValue = 0 }, completionHandler: { [weak self] in
            if let self, !self.chromeShown { self.chrome.isHidden = true }
        })
    }

    override func updateTrackingAreas() {
        super.updateTrackingAreas()
        trackingAreas.forEach(removeTrackingArea)
        addTrackingArea(NSTrackingArea(rect: bounds, options: [.mouseMoved, .activeInKeyWindow, .inVisibleRect], owner: self))
    }
    override func mouseMoved(with event: NSEvent) { showChrome() }

    // MARK: 换图

    /// 换到上一张 / 下一张（单页模式的多图是上一页 / 下一页）
    private func step(_ d: Int, animated: Bool = true, stripAtEnd: Bool = false) {
        guard !closing else { return }
        settleNow()
        hero.isHidden = true
        guard slides[d > 0 ? 2 : 0] != nil else { nudge(d); return }
        pages[1].resetZoom(animated: false)
        let target = -CGFloat(d) * (bounds.width + Self.pageGap)
        let finish = { [weak self] in
            guard let self else { return }
            if d > 0 {
                self.pages.append(self.pages.removeFirst())
                self.slides = [self.slides[1], self.slides[2], nil]
            } else {
                self.pages.insert(self.pages.removeLast(), at: 0)
                self.slides = [nil, self.slides[0], self.slides[1]]
            }
            self.offset = 0
            self.syncStrip(startAtEnd: stripAtEnd)
            self.layoutPages()
            self.loadAround()
            self.syncChrome()
            if self.localItems == nil { self.host?.viewerDidMove(to: self.current.item) }
            else { self.host?.reportState() }
        }
        // 从连续阅读里出去没有可滑的那一页，直接换
        guard animated, !stripOn else { finish(); return }
        animToken += 1
        let token = animToken
        pendingStep = finish
        NSAnimationContext.runAnimationGroup { ctx in
            ctx.duration = GalleryMotion.move
            ctx.timingFunction = GalleryMotion.ease
            ctx.allowsImplicitAnimation = true
            self.offset = target
            self.layoutPages()
        }
        DispatchQueue.main.asyncAfter(deadline: .now() + GalleryMotion.move) { [weak self] in
            guard let self, self.animToken == token, let f = self.pendingStep else { return }
            self.pendingStep = nil
            f()
        }
    }

    /// 左右键、点左右两侧：连续阅读里是上一页 / 下一页，到头了接上一件 / 下一件
    private func pageKey(_ d: Int, manual: Bool = true) {
        // 右到左（漫画）：一页一页翻的多图里，左边是下一页
        var d = d
        if manual, !stripOn, ["rtl", "double_rtl"].contains(prefs.readerMode),
           let it = itemAt(current.item), it.pageCount > 1 { d = -d }
        if stripOn, !strip.vertical {
            settleNow()
            if strip.step(d) { return }
            step(d, stripAtEnd: d < 0)
        } else if stripOn {
            jumpItem(d)        // 上下连续时左右键换作品
        } else {
            step(d, stripAtEnd: d < 0)
        }
    }

    /// 到头了：轻轻顶一下
    private func nudge(_ d: Int) {
        guard !stripOn else { return }
        offset = -CGFloat(d) * 14
        layoutPages()
        settleBack()
    }

    private func settleBack() {
        NSAnimationContext.runAnimationGroup({ ctx in
            ctx.duration = GalleryMotion.move
            ctx.timingFunction = GalleryMotion.ease
            ctx.allowsImplicitAnimation = true
            self.offset = 0; self.dismissY = 0
            if !self.detailShown { self.detailProgress = 0 }
            self.layoutPages()
            self.layoutDetail()
            self.backdrop.animator().alphaValue = 1
        }, completionHandler: { [weak self] in
            if let self, !self.detailShown, self.detailProgress <= 0.001 { self.detailSheet.isHidden = true }
        })
    }

    /// 下拉时 pages[1] / strip 会跟着往下移，指针很快会落到 backdrop / GalleryViewer 自己上；
    /// 必须在这里兜底接住全部滚轮/触控板手势（特别是 .ended/.cancelled），否则手势收尾会漏掉导致图卡在半空，且不漏给底下的网格。
    override func scrollWheel(with event: NSEvent) {
        pageScroll(event)
    }

    private func finishGesture(cancelled: Bool) {
        gesturing = false
        let currentAxis = axis
        axis = nil
        if currentAxis == .horizontal {
            let go = abs(dragX) > bounds.width * 0.16 || abs(lastDX) > 8
            let d = dragX < 0 ? 1 : -1
            if !cancelled, go, slides[d > 0 ? 2 : 0] != nil { step(d, stripAtEnd: d < 0) } else { settleBack() }
        } else if currentAxis == .vertical {
            if !cancelled, dismissY > 90 || (dismissY > 28 && lastDY > 6) {
                if !drillStack.isEmpty { popDrill() } else { close() }
            } else if !cancelled, !detailShown, detailProgress > 0.22 || (detailProgress > 0.08 && lastDY < -5) {
                openDetail(scrollToRelated: false)
            } else {
                settleBack()
            }
        } else if dismissY != 0 || offset != 0 || (!detailShown && detailProgress > 0) {
            settleBack()
        }
    }

    /// 没放大时的滚动：横向跟手换图，往下拉关闭，往上推展开统一详情页。began：连续阅读把一次竖向手势转交过来时的第一下
    func pageScroll(_ e: NSEvent, began: Bool = false) {
        guard !closing else { return }
        if e.phase == [] && e.momentumPhase == [] && !began {
            // 鼠标滚轮：一格换一张
            if gesturing || dismissY != 0 || offset != 0 { finishGesture(cancelled: false) }
            guard e.timestamp - lastWheel > 0.1 else { return }
            let d = abs(e.scrollingDeltaX) > abs(e.scrollingDeltaY) ? -e.scrollingDeltaX : -e.scrollingDeltaY
            if abs(d) > 0.5 { lastWheel = e.timestamp; step(d > 0 ? 1 : -1) }
            return
        }
        // 惯性阶段若还在 gesturing（例如系统合并跳过 .ended），先落定关闭或回弹再忽略惯性
        if e.momentumPhase != [] {
            if gesturing || dismissY != 0 || offset != 0 || (!detailShown && detailProgress > 0) { finishGesture(cancelled: false) }
            return
        }
        if e.phase.contains(.began) || began || (!gesturing && e.phase.contains(.changed)) {
            settleNow()
            gesturing = true
            axis = began ? .vertical : nil
            dragX = 0; dragY = 0; lastDX = 0; lastDY = 0
        }
        if e.phase.contains(.ended) || e.phase.contains(.cancelled) {
            if gesturing || dismissY != 0 || offset != 0 || (!detailShown && detailProgress > 0) {
                finishGesture(cancelled: e.phase.contains(.cancelled))
            }
            return
        }
        guard gesturing else { return }
        if e.phase.contains(.changed) || e.phase.contains(.began) || began {
            dragX += e.scrollingDeltaX; dragY += e.scrollingDeltaY
            lastDX = e.scrollingDeltaX; lastDY = e.scrollingDeltaY
            if axis == nil, hypot(dragX, dragY) > 6 { axis = abs(dragX) >= abs(dragY) ? .horizontal : .vertical }
            if axis == .horizontal {
                // 那一边没有图了就拉不太动
                let blocked = (dragX < 0 && slides[2] == nil) || (dragX > 0 && slides[0] == nil)
                offset = blocked ? dragX * 0.25 : dragX
                layoutPages()
            } else if axis == .vertical {
                if dragY >= 0 {
                    detailProgress = 0
                    dismissY = dragY
                    layoutPages()
                    layoutDetail()
                    backdrop.alphaValue = 1 - min(0.85, max(0, dismissY) / 420)
                    if chromeShown { hideChrome() }
                } else {
                    dismissY = 0
                    backdrop.alphaValue = 1
                    if detailProgress <= 0.001, let it = itemAt(current.item) {
                        detailSheet.show(item: it, prefs: prefs, scrollToRelated: false)
                    }
                    detailProgress = min(1, max(0, -dragY / 260))
                    layoutPages()
                    layoutDetail()
                }
            }
        }
    }

    // MARK: 鼠标

    override func mouseDown(with event: NSEvent) {
        mouseDownAt = event.locationInWindow
        dragged = false
    }
    override func mouseDragged(with event: NSEvent) {
        if hypot(event.locationInWindow.x - mouseDownAt.x, event.locationInWindow.y - mouseDownAt.y) > 4 { dragged = true }
        guard dragged else { return }
        if stripOn { if strip.isZoomed { strip.pan(dx: event.deltaX, dy: event.deltaY) } }
        else { pages[1].pan(dx: event.deltaX, dy: event.deltaY) }
    }
    override func mouseUp(with event: NSEvent) {
        guard !dragged, !closing else { return }
        settleNow()
        let p = convert(event.locationInWindow, from: nil)
        if detailShown {
            if !detailSheet.frame.contains(p) { closeDetail() }
            return
        }
        guard let it = itemAt(current.item) else { return }
        let reading = it.pageCount > 1          // 多图：照 JHenTai，按屏幕分三块
        if reading, !zoomed {
            if p.x < bounds.width / 3 { pageKey(-1); return }
            if p.x > bounds.width * 2 / 3 { pageKey(1); return }
        } else if !reading, !zoomed, !pages[1].fittedRect().contains(p) {
            goBack()                            // 单张：点图外面退回上一层 / 关掉
            return
        }
        if event.clickCount >= 2 {
            // 默认双击顺滑放大/还原（设置里显式开启「双击收藏」才走收藏）
            if prefs.dblFav, it.isRemote, !zoomed { favCurrent(at: p) }
            else if stripOn {
                if strip.isZoomed { strip.resetZoom(animated: true) }
                else if let doc = strip.documentView {
                    NSAnimationContext.runAnimationGroup { ctx in
                        ctx.duration = GalleryMotion.move
                        ctx.timingFunction = GalleryMotion.ease
                        strip.animator().setMagnification(2.2, centeredAt: doc.convert(p, from: self))
                    }
                }
            }
            else if pages[1].isZoomed { pages[1].resetZoom(animated: true) }
            else { pages[1].zoom(to: 2.5, at: convert(p, to: pages[1])) }
            return
        }
        // 单击零延迟即时切换工具条显隐，消除 200ms 人工迟滞
        if chromeShown { hideChrome() } else { showChrome() }
    }

    override func smartMagnify(with event: NSEvent) {
        guard !stripOn else { return }
        let page = pages[1]
        if page.isZoomed { page.resetZoom(animated: true) }
        else { page.zoom(to: 2.5, at: page.convert(event.locationInWindow, from: nil)) }
    }

    // MARK: 收藏

    private func favCurrent(at point: NSPoint?) {
        guard let host, let it = itemAt(current.item), it.isRemote else { return }
        if it.faved {
            // 双击画面只做收藏不误取消；点击爱心按钮在 pixiv 下支持取消收藏。
            if point != nil {
                heartBurst(at: point!)
                return
            }
            if it.source == "pixiv" {
                host.toggleFavorite(item: it) { [weak self] _ in self?.syncChrome() }
            } else {
                host.toast("已经收藏过了")
            }
            return
        }
        if let point { heartBurst(at: point) }
        host.favorite(item: it) { [weak self] _ in self?.syncChrome() }
    }

    private func heartBurst(at p: NSPoint) {
        guard let img = NSImage(systemSymbolName: "heart.fill", accessibilityDescription: nil)?
            .withSymbolConfiguration(.init(pointSize: 84, weight: .semibold).applying(.init(paletteColors: [GalleryTheme.rose]))),
              let cg = img.cgImage(forProposedRect: nil, context: nil, hints: nil) else { return }
        let heart = CALayer()
        heart.contents = cg
        heart.bounds = CGRect(origin: .zero, size: img.size)
        heart.position = p
        heart.opacity = 0
        layer?.addSublayer(heart)
        let s = CAKeyframeAnimation(keyPath: "transform.scale")
        s.values = [0.5, 1.0, 1.0, 1.06]; s.keyTimes = [0, 0.25, 0.7, 1]
        let o = CAKeyframeAnimation(keyPath: "opacity")
        o.values = [0, 1, 1, 0]; o.keyTimes = [0, 0.2, 0.65, 1]
        let g = CAAnimationGroup()
        g.animations = [s, o]; g.duration = 0.45
        g.timingFunction = GalleryMotion.ease
        CATransaction.begin()
        CATransaction.setCompletionBlock { heart.removeFromSuperlayer() }
        heart.add(g, forKey: "burst")
        CATransaction.commit()
    }

    private func currentImage() -> CGImage? { stripOn ? strip.image(at: strip.current) : pages[1].image }

    private func showMore() {
        guard let host, let it = itemAt(current.item) else { return }
        // 和网格里右键是同一份系统菜单（已内置拷贝原图）
        let menu = host.itemMenu(for: it, page: currentPage, gridIndex: localItems == nil ? current.item : nil)
        if let b = toolCap.subviews.last { menu.popUp(positioning: nil, at: NSPoint(x: 0, y: b.bounds.maxY + 10), in: b) }
        showChrome()
    }
    @objc private func copyImage() {
        guard let it = itemAt(current.item) else { return }
        host?.copyImage(item: it, page: currentPage, preview: currentImage())
    }
    @objc func undo(_ sender: Any?) {
        host?.undoLastTrash()
    }

    private func stepZoom(factor: CGFloat) {
        if stripOn {
            let next = strip.magnification * factor
            if next <= 1.05 { strip.resetZoom(animated: true) }
            else { strip.setZoom(to: next, animated: true) }
        } else {
            let next = pages[1].magnification * factor
            if next <= 1.05 {
                pages[1].resetZoom(animated: true)
            } else {
                pages[1].zoom(to: min(8, next), at: NSPoint(x: pages[1].bounds.midX, y: pages[1].bounds.midY))
            }
        }
    }

    private func resetZoomLevel() {
        if stripOn { strip.resetZoom(animated: true) }
        else { pages[1].resetZoom(animated: true) }
    }

    // MARK: 键盘

    override func performKeyEquivalent(with event: NSEvent) -> Bool {
        guard window?.firstResponder === self, event.modifierFlags.intersection(.deviceIndependentFlagsMask) == .command else {
            return super.performKeyEquivalent(with: event)
        }
        if event.keyCode == 51 || event.keyCode == 117 {
            if localItems == nil { host?.deleteItem(current.item) }
            return true
        }
        switch event.charactersIgnoringModifiers?.lowercased() {
        case "c": copyImage(); return true
        case "z": host?.undoLastTrash(); return true
        case "s": if let it = itemAt(current.item) { host?.download(item: it, page: currentPage) }; return true
        case "i": toggleDetail(scrollToRelated: false); return true
        case "=", "+":
            stepZoom(factor: 1.25)
            return true
        case "-":
            stepZoom(factor: 1 / 1.25)
            return true
        case "0":
            resetZoomLevel()
            return true
        default: return super.performKeyEquivalent(with: event)
        }
    }

    override func keyDown(with event: NSEvent) {
        switch event.keyCode {
        case 53: goBack()
        case 51, 117:
            // 防误删：不再单按裸 ⌫ 静默删除，改为提示使用 ⌘⌫
            if localItems == nil, let it = itemAt(current.item), !it.isRemote {
                host?.toast("按 ⌘⌫ 删除")
            }
        case 123: pageKey(-1)
        case 124: pageKey(1)
        case 126: if stripOn, strip.vertical { strip.scrollByScreen(-1) } else { jumpItem(-1) }
        case 125: if stripOn, strip.vertical { strip.scrollByScreen(1) } else { jumpItem(1) }
        case 116: pageKey(-1)                          // PageUp
        case 121: pageKey(1)                           // PageDown
        case 49: if !event.isARepeat { close() }       // 再按一下空格关掉（照预览）
        default:
            switch event.charactersIgnoringModifiers?.lowercased() {
            case "f", "l": favCurrent(at: nil)
            case "r": if itemAt(current.item)?.isRemote == true { openDetail(scrollToRelated: true) }
            case "d": if let it = itemAt(current.item) { host?.download(item: it, page: currentPage) }
            case "w": if let it = itemAt(current.item) { host?.setAsWallpaper(item: it, page: currentPage) }
            case "i": toggleDetail(scrollToRelated: false)                                   // 展开/收起详情
            case "m": showMore()                                                             // 操作菜单
            case "a": toggleAuto()
            case "=", "+":
                stepZoom(factor: 1.25)
            case "-":
                stepZoom(factor: 1 / 1.25)
            case "0":
                resetZoomLevel()
            default: break
            }
        }
    }

    override func keyUp(with event: NSEvent) {
        // 按住空格打开的：松开就回去
        if event.keyCode == 49, host?.spaceReleased(at: event.timestamp) == true { close() }
    }

    /// 虹夏说「下一张 / 上一张」
    func remoteStep(_ d: Int) { pageKey(d, manual: false) }

    /// 自动翻页 / 幻灯片：多图作品逐页翻完，单图作品按间隔自动切到下一件作品。
    private func toggleAuto() {
        if autoTimer != nil {
            autoTimer?.invalidate(); autoTimer = nil
            host?.toast("幻灯片：关")
            return
        }
        guard let it = itemAt(current.item) else { return }
        let sec = max(1, Double(prefs.readerAuto) ?? 3)
        let isGallerySlideshow = it.pageCount <= 1
        host?.toast(isGallerySlideshow ? "幻灯片播放：每 \(Int(sec)) 秒" : "自动翻页：每 \(Int(sec)) 秒")
        autoTimer = Timer.scheduledTimer(withTimeInterval: sec, repeats: true) { [weak self] _ in
            guard let self, !self.closing, let cur = self.itemAt(self.current.item) else { return }
            if cur.pageCount <= 1 {
                if self.itemAt(self.current.item + 1) != nil {
                    self.jumpItem(1)
                } else {
                    self.autoTimer?.invalidate(); self.autoTimer = nil
                    self.host?.toast("已到最后一张")
                }
                return
            }
            let atEnd = self.stripOn ? self.strip.current + 1 >= cur.pageCount : self.current.page + 1 >= self.slideCount(cur)
            if atEnd {
                self.autoTimer?.invalidate(); self.autoTimer = nil
                self.host?.toast("翻完了")
            } else {
                self.pageKey(1, manual: false)
            }
        }
    }
    var autoOn: Bool { autoTimer != nil }

    /// 上下键：直接到上一件 / 下一件（跳过这件剩下的页）
    private func jumpItem(_ d: Int) {
        settleNow()
        guard itemAt(current.item + d) != nil else { nudge(d); return }
        let target = Slide(item: current.item + d, page: 0)
        if d > 0 { slides[2] = target; fill(2) } else { slides[0] = target; fill(0) }
        step(d)
    }

    // MARK: agent 实测

    #if DEBUG
    /// 造一串带阶段的触控板滚动事件喂给当前这一页，验证换图和下拉关闭的方向与判定（每次 6 步）
    private func fakeSwipe(dx: Int32, dy: Int32) {
        func send(_ phase: Int64, _ x: Int32, _ y: Int32) {
            guard let cg = CGEvent(scrollWheelEvent2Source: nil, units: .pixel, wheelCount: 2, wheel1: y, wheel2: x, wheel3: 0) else { return }
            cg.setIntegerValueField(.scrollWheelEventIsContinuous, value: 1)
            cg.setIntegerValueField(.scrollWheelEventScrollPhase, value: phase)
            guard let e = NSEvent(cgEvent: cg) else { return }
            if stripOn { strip.scrollWheel(with: e) } else { pages[1].scrollWheel(with: e) }
        }
        send(1, dx, dy)
        for _ in 0..<5 { send(2, dx, dy) }
        send(4, 0, 0)
    }
    #endif

    func testCommand(_ arg: String) -> String {
        #if DEBUG
        let parts = arg.split(separator: "=", maxSplits: 1).map(String.init)
        switch parts[0] {
        case "next": pageKey(1)
        case "prev": pageKey(-1)
        case "down": jumpItem(1)
        case "up": jumpItem(-1)
        case "close": close()
        case "back": goBack()
        case "detail": openDetail(scrollToRelated: false, animated: false)
        case "detail-related": openDetail(scrollToRelated: true, animated: false)
        case "detail-close": closeDetail(animated: false)
        case "drill":
            let list = detailSheet.firstRelatedItemList
            guard !list.isEmpty else { return "没有相似作品可下钻" }
            drillInto(list: list, index: 0)
        case "pop-drill": popDrill()
        case "detail-state": return "detail=\(detailShown) stack=\(drillStack.count) \(detailSheet.testSummary)"
        case "zoom": if !stripOn { pages[1].zoom(to: 2.5, at: NSPoint(x: pages[1].bounds.midX, y: pages[1].bounds.midY)) }
        case "unzoom": pages[1].resetZoom(animated: true)
        case "heart": heartBurst(at: NSPoint(x: bounds.midX, y: bounds.midY))
        case "chrome": showChrome()
        case "slider":
            pageSlider.doubleValue = Double(parts.count > 1 ? Int(parts[1]) ?? 1 : 1)
            sliderMoved()
        case "film": filmstrip.onSelect?((parts.count > 1 ? Int(parts[1]) ?? 1 : 1) - 1)   // 点缩略图条的第几张
        case "ugoira": return pages[1].ugoiraState
        case "auto": toggleAuto(); return "自动翻页=\(autoOn)"
        case "swipe-left": fakeSwipe(dx: -60, dy: 0)
        case "swipe-right": fakeSwipe(dx: 60, dy: 0)
        case "swipe-short": fakeSwipe(dx: -8, dy: 0)
        case "pull-down": fakeSwipe(dx: 0, dy: 40)
        case "pull-up": fakeSwipe(dx: 0, dy: -40)
        case "pull-short": fakeSwipe(dx: 0, dy: 6)
        case "state":
            let img = currentImage()
            let mag = stripOn ? strip.magnification : pages[1].magnification
            return "item=\(current.item) page=\(currentPage) image=\(img.map { "\($0.width)x\($0.height)" } ?? "无") mag=\(mag) "
                + "mode=\(stripOn ? (strip.vertical ? "上下连续" : "左右连续") : "单页") pages=\(itemAt(current.item)?.pageCount ?? 0) "
                + "本摊=\(stripOn ? [strip.current] : pagesOf(current)) chrome=\(chromeShown) pending=\(pendingStep != nil || pendingHero != nil) \(filmstrip.testState) detail=\(detailShown) stack=\(drillStack.count)"
        default: return "不认识 \(arg)"
        }
        return "ok"
        #else
        return "debug-only"
        #endif
    }
}

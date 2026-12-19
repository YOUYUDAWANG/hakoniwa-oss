import AppKit
import QuartzCore
import SDWebImage
import SwiftUI

/// 探索页海报卡轻量快照（值类型，零 SwiftUI Observable 监听风暴）。
struct ExploreWallCardData: Equatable {
    let item: ExploreTitle
    let primaryScore: String?
    let doubanLabel: String?
    let metaLine: String

    static func == (lhs: Self, rhs: Self) -> Bool {
        lhs.item.id == rhs.item.id
            && lhs.item.title == rhs.item.title
            && lhs.item.poster == rhs.item.poster
            && lhs.item.embyId == rhs.item.embyId
            && lhs.primaryScore == rhs.primaryScore
            && lhs.doubanLabel == rhs.doubanLabel
            && lhs.metaLine == rhs.metaLine
    }
}

/// 探索页原生 AppKit 120fps 回收池海报墙（与片库 `PosterCollectionWall` 共用 Metal 原生 `FastArtworkLayerView` + `CinemaRatingPillRenderer` 引擎）：
/// - `NSScrollView` + `NSCollectionView` 真细胞复用 + `NSCollectionViewPrefetching` 预解码下两排；
/// - 评分胶囊与「在库」徽章均为预渲染 `@2x` BGRA8888 `CGImage` 纹理，滚屏时零 `NSTextField` / 零 CoreText / 零 SwiftUI 重绘；
/// - 高速甩屏（`>1400 pt/s`）暂缓未命中盘/网解码，减速或停手立刻批量补齐；
/// - 滚屏期间延后后台豆瓣评分刷入与悬停预览，杜绝甩屏掉帧。
struct ExploreCollectionWall<HeroContent: View, StickyContent: View, FooterContent: View>: NSViewRepresentable {
    let cards: [ExploreWallCardData]
    let posterScale: Double
    let hasHero: Bool
    let heroKey: Int
    let stickyKey: Int
    let hasFooter: Bool
    let footerKey: Int
    let resetScrollToken: Int
    let onDeepChange: (Bool) -> Void
    let onPinnedChange: (Bool) -> Void
    let makeHeroView: () -> HeroContent
    let makeStickyView: () -> StickyContent
    let makeFooterView: () -> FooterContent
    let onOpen: (ExploreTitle) -> Void
    let onOpenLibrary: (String) -> Void
    let onAskNijika: (ExploreTitle) -> Void
    let onAnticipate: (ExploreTitle) -> Void
    let onHoverFeatured: (ExploreTitle) -> Void
    let onReachBottom: (Int) -> Void

    func makeCoordinator() -> Coordinator {
        Coordinator(parent: self)
    }

    func makeNSView(context: Context) -> NSScrollView {
        context.coordinator.buildScrollView()
    }

    func updateNSView(_ scrollView: NSScrollView, context: Context) {
        context.coordinator.update(with: self)
    }

    @MainActor
    final class Coordinator: NSObject, NSCollectionViewDataSource, NSCollectionViewDelegateFlowLayout, NSCollectionViewPrefetching {
        private var cellID: NSUserInterfaceItemIdentifier { NSUserInterfaceItemIdentifier("CinemaExplorePosterItem") }

        private var parent: ExploreCollectionWall
        private let scrollView = NSScrollView()
        private let collectionView = NSCollectionView()
        private let flowLayout = CinemaPosterFlowLayout()

        private let heroHost: NSHostingView<HeroContent>
        private let stickyHost: NSHostingView<StickyContent>
        private let footerHost: NSHostingView<FooterContent>

        private var cards: [ExploreWallCardData] = []
        private var lastCardIDs: [Int] = []
        private var lastCardsFingerprint: Int = 0
        private var lastHasHero = false
        private var lastHeroKey: Int = .min
        private var lastStickyKey: Int = .min
        private var lastFooterKey: Int = .min
        private var lastHasFooter = false
        private var lastPosterScale: Double = 1.0
        private var lastResetToken = -1
        private var lastWidth: CGFloat = 0
        private let topBarHeight: CGFloat = 56
        private var heroHeight: CGFloat = 0
        private var stickyHeight: CGFloat = 0
        private var footerHeight: CGFloat = 0
        private var lastDeep = false
        private var lastPinned = false
        private var lastNearEndID: Int? = nil

        private var stickyNaturalY: CGFloat {
            parent.hasHero ? heroHeight : 0
        }

        private(set) var isLiveScrolling = false
        private(set) var isFastFlinging = false
        private var pendingVisibleReconfigure = false
        private var lastClipY: CGFloat = 0
        private var lastBoundsTime: CFTimeInterval = 0
        private var prefetchOps: [IndexPath: SDWebImageOperation] = [:]

        private var boundsObserver: NSObjectProtocol?
        private var startScrollObserver: NSObjectProtocol?
        private var endScrollObserver: NSObjectProtocol?
        private var resizeObserver: NSObjectProtocol?

        private var anticipateTask: Task<Void, Never>?
        private var heroHoverTask: Task<Void, Never>?

        init(parent: ExploreCollectionWall) {
            self.parent = parent
            self.heroHost = NSHostingView(rootView: parent.makeHeroView())
            self.stickyHost = NSHostingView(rootView: parent.makeStickyView())
            self.footerHost = NSHostingView(rootView: parent.makeFooterView())
            super.init()
        }

        deinit {
            anticipateTask?.cancel()
            heroHoverTask?.cancel()
            [boundsObserver, startScrollObserver, endScrollObserver, resizeObserver]
                .compactMap { $0 }
                .forEach { NotificationCenter.default.removeObserver($0) }
        }

        private static func fingerprint(of cards: [ExploreWallCardData]) -> Int {
            var h = Hasher()
            h.combine(cards.count)
            for c in cards {
                h.combine(c.item.id)
                h.combine(c.item.title)
                h.combine(c.item.poster)
                h.combine(c.item.embyId)
                h.combine(c.primaryScore)
                h.combine(c.doubanLabel)
                h.combine(c.metaLine)
            }
            return h.finalize()
        }

        func buildScrollView() -> NSScrollView {
            scrollView.drawsBackground = false
            scrollView.borderType = .noBorder
            scrollView.hasVerticalScroller = true
            scrollView.hasHorizontalScroller = false
            scrollView.scrollerStyle = .overlay
            scrollView.automaticallyAdjustsContentInsets = false
            scrollView.contentInsets = NSEdgeInsets(top: topBarHeight, left: 0, bottom: 0, right: 0)
            scrollView.scrollerInsets = NSEdgeInsets(top: topBarHeight, left: 0, bottom: 0, right: 0)
            scrollView.wantsLayer = true

            flowLayout.scrollDirection = .vertical
            flowLayout.minimumInteritemSpacing = 18
            flowLayout.minimumLineSpacing = 24

            collectionView.collectionViewLayout = flowLayout
            collectionView.backgroundColors = [.clear]
            collectionView.isSelectable = false
            collectionView.allowsEmptySelection = true
            collectionView.dataSource = self
            collectionView.delegate = self
            collectionView.prefetchDataSource = self
            collectionView.register(ExplorePosterCollectionItem.self, forItemWithIdentifier: cellID)

            scrollView.documentView = collectionView

            heroHost.wantsLayer = true
            heroHost.layer?.backgroundColor = NSColor.clear.cgColor
            collectionView.addSubview(heroHost)

            footerHost.wantsLayer = true
            footerHost.layer?.backgroundColor = NSColor.clear.cgColor
            footerHost.isHidden = true
            collectionView.addSubview(footerHost)

            // 吸顶筛选栏直接挂在 scrollView 顶层（与片库 PosterCollectionWall 一致）：既视觉置顶又永远优先命中点击
            stickyHost.wantsLayer = true
            stickyHost.layer?.backgroundColor = NSColor.clear.cgColor
            scrollView.addSubview(stickyHost)

            scrollView.contentView.postsBoundsChangedNotifications = true
            scrollView.contentView.postsFrameChangedNotifications = true

            boundsObserver = NotificationCenter.default.addObserver(
                forName: NSView.boundsDidChangeNotification,
                object: scrollView.contentView,
                queue: .main
            ) { [weak self] _ in
                MainActor.assumeIsolated { self?.handleScrollChanged() }
            }
            resizeObserver = NotificationCenter.default.addObserver(
                forName: NSView.frameDidChangeNotification,
                object: scrollView.contentView,
                queue: .main
            ) { [weak self] _ in
                MainActor.assumeIsolated { self?.handleWidthChangedIfNeeded() }
            }
            startScrollObserver = NotificationCenter.default.addObserver(
                forName: NSScrollView.willStartLiveScrollNotification,
                object: scrollView,
                queue: .main
            ) { [weak self] _ in
                MainActor.assumeIsolated {
                    guard let self else { return }
                    self.isLiveScrolling = true
                    self.lastClipY = self.scrollView.contentView.bounds.origin.y
                    self.lastBoundsTime = CACurrentMediaTime()
                    self.anticipateTask?.cancel()
                    self.heroHoverTask?.cancel()
                    self.clearAllVisibleHovers()
                }
            }
            endScrollObserver = NotificationCenter.default.addObserver(
                forName: NSScrollView.didEndLiveScrollNotification,
                object: scrollView,
                queue: .main
            ) { [weak self] _ in
                MainActor.assumeIsolated {
                    guard let self else { return }
                    self.isLiveScrolling = false
                    if self.isFastFlinging {
                        self.isFastFlinging = false
                        self.flushVisiblePendingImages()
                    }
                    if self.pendingVisibleReconfigure {
                        self.pendingVisibleReconfigure = false
                        for ip in self.collectionView.indexPathsForVisibleItems() where ip.item < self.cards.count {
                            self.configureVisibleItem(at: ip)
                        }
                    }
                }
            }

            update(with: parent)
            return scrollView
        }

        func update(with newParent: ExploreCollectionWall) {
            self.parent = newParent

            let heroChanged = (lastHasHero != newParent.hasHero) || (lastHeroKey != newParent.heroKey)
            if heroChanged {
                lastHasHero = newParent.hasHero
                lastHeroKey = newParent.heroKey
                heroHost.isHidden = !newParent.hasHero
                if newParent.hasHero {
                    heroHost.rootView = newParent.makeHeroView()
                }
            }

            let stickyChanged = (lastStickyKey != newParent.stickyKey)
            if stickyChanged {
                lastStickyKey = newParent.stickyKey
                stickyHost.rootView = newParent.makeStickyView()
            }

            let footerChanged = (lastHasFooter != newParent.hasFooter) || (lastFooterKey != newParent.footerKey)
            if footerChanged {
                lastHasFooter = newParent.hasFooter
                lastFooterKey = newParent.footerKey
                footerHost.isHidden = !newParent.hasFooter
                if newParent.hasFooter {
                    footerHost.rootView = newParent.makeFooterView()
                }
            }

            let fp = Self.fingerprint(of: newParent.cards)
            let scaleChanged = abs(lastPosterScale - newParent.posterScale) > 0.005
            let layoutChanged = scaleChanged || heroChanged || stickyChanged || footerChanged

            if layoutChanged {
                lastPosterScale = newParent.posterScale
                remeasureHostsAndMetrics(force: true)
            }

            if scaleChanged || fp != lastCardsFingerprint {
                let newIDs = newParent.cards.map(\.item.id)
                let isAppendOnly = !scaleChanged
                    && !lastCardIDs.isEmpty
                    && newIDs.count > lastCardIDs.count
                    && Array(newIDs.prefix(lastCardIDs.count)) == lastCardIDs

                cards = newParent.cards
                lastCardsFingerprint = fp

                if scaleChanged {
                    cancelAllPrefetches()
                    lastCardIDs = newIDs
                    lastNearEndID = nil
                    collectionView.reloadData()
                } else if isAppendOnly {
                    let oldCount = lastCardIDs.count
                    lastCardIDs = newIDs
                    let paths = Set((oldCount..<newIDs.count).map { IndexPath(item: $0, section: 0) })
                    collectionView.insertItems(at: paths)
                } else if newIDs == lastCardIDs {
                    if isLiveScrolling || isFastFlinging {
                        pendingVisibleReconfigure = true
                    } else {
                        pendingVisibleReconfigure = false
                        for ip in collectionView.indexPathsForVisibleItems() where ip.item < cards.count {
                            configureVisibleItem(at: ip)
                        }
                    }
                } else {
                    cancelAllPrefetches()
                    lastCardIDs = newIDs
                    lastNearEndID = nil
                    collectionView.reloadData()
                }
            }

            if lastResetToken != newParent.resetScrollToken {
                lastResetToken = newParent.resetScrollToken
                scrollToTop()
            }

            positionOverlayHosts()
        }

        private func scrollToTop() {
            isFastFlinging = false
            scrollView.contentView.scroll(to: NSPoint(x: 0, y: -topBarHeight))
            scrollView.reflectScrolledClipView(scrollView.contentView)
            handleScrollChanged()
        }

        private func handleWidthChangedIfNeeded() {
            let w = scrollView.contentView.bounds.width
            guard w > 120, abs(w - lastWidth) > 1 else { return }
            remeasureHostsAndMetrics(force: true)
            positionOverlayHosts()
        }

        private func remeasureHostsAndMetrics(force: Bool) {
            let rawW = scrollView.contentView.bounds.width
            let w = rawW > 120 ? rawW : 960
            if !force && abs(w - lastWidth) <= 1 { return }
            if rawW > 120 { lastWidth = rawW }

            // 测量顶部大剧照 Hero 与吸顶筛选条高度（仅在内容/宽度变化时执行，悬停与滚屏全程零调用）
            if parent.hasHero {
                heroHost.frame = NSRect(x: 0, y: 0, width: w, height: max(1, heroHeight))
                heroHost.layoutSubtreeIfNeeded()
                heroHeight = max(0, ceil(heroHost.fittingSize.height))
            } else {
                heroHeight = 0
            }

            stickyHost.frame = NSRect(x: 0, y: topBarHeight + stickyNaturalY, width: w, height: max(1, stickyHeight))
            stickyHost.layoutSubtreeIfNeeded()
            stickyHeight = max(44, ceil(stickyHost.fittingSize.height))

            if parent.hasFooter {
                footerHost.frame = NSRect(x: 0, y: 0, width: w, height: max(1, footerHeight))
                footerHost.layoutSubtreeIfNeeded()
                footerHeight = max(44, ceil(footerHost.fittingSize.height))
            } else {
                footerHeight = 0
            }

            let gutter = CinemaTheme.gutter
            let availW = max(320, w - gutter * 2)
            let spacing: CGFloat = 18
            let targetMinW: CGFloat = max(116, min(220, round(154 * parent.posterScale)))
            let cols = max(2, Int(floor((availW + spacing) / (targetMinW + spacing))))
            let itemW = floor((availW - spacing * CGFloat(cols - 1)) / CGFloat(cols))
            let artH = round(itemW * 3.0 / 2.0)
            let itemH = artH + 7 + 38

            flowLayout.minimumInteritemSpacing = spacing
            flowLayout.minimumLineSpacing = 24
            flowLayout.itemSize = NSSize(width: itemW, height: itemH)
            let topInset = stickyNaturalY + stickyHeight + (cards.isEmpty ? 0 : 12)
            let bottomInset: CGFloat = parent.hasFooter ? (footerHeight + 56) : 56
            flowLayout.sectionInset = NSEdgeInsets(top: topInset, left: gutter, bottom: bottomInset, right: gutter)
            flowLayout.invalidateLayout()
        }

        private func positionOverlayHosts() {
            let w = max(scrollView.contentView.bounds.width, collectionView.bounds.width)
            guard w > 60 else { return }
            let clipY = scrollView.contentView.bounds.origin.y
            let scrollY = clipY + topBarHeight
            CATransaction.begin()
            CATransaction.setDisableActions(true)
            if parent.hasHero {
                let targetHero = NSRect(x: 0, y: 0, width: w, height: heroHeight)
                if heroHost.frame != targetHero { heroHost.frame = targetHero }
                // Hero 滚入顶栏前平滑淡出并隐藏，彻底杜绝标题/按钮穿帮到交通灯与顶栏胶囊背后
                let fadeStart: CGFloat = 70
                let fadeEnd: CGFloat = 200
                let alpha = max(0, min(1, 1 - (scrollY - fadeStart) / (fadeEnd - fadeStart)))
                if abs(heroHost.alphaValue - alpha) > 0.005 {
                    heroHost.alphaValue = alpha
                }
                heroHost.isHidden = alpha <= 0.01
            } else {
                heroHost.isHidden = true
            }
            let stickyInScrollY = max(topBarHeight, topBarHeight + stickyNaturalY - scrollY)
            let targetSticky = NSRect(x: 0, y: stickyInScrollY, width: w, height: stickyHeight)
            if stickyHost.frame != targetSticky { stickyHost.frame = targetSticky }
            if parent.hasFooter {
                let docH = max(collectionView.bounds.height, flowLayout.collectionViewContentSize.height)
                let targetFooter = NSRect(x: 0, y: max(stickyNaturalY + stickyHeight + 24, docH - footerHeight - 36), width: w, height: footerHeight)
                if footerHost.frame != targetFooter { footerHost.frame = targetFooter }
            }
            CATransaction.commit()
        }

        private func handleScrollChanged() {
            let clip = scrollView.contentView.bounds
            let now = CACurrentMediaTime()
            let dt = now - lastBoundsTime
            if dt > 0.004 && dt < 0.25 {
                let speed = abs(clip.origin.y - lastClipY) / CGFloat(dt)
                if speed > 1400 {
                    isFastFlinging = true
                } else if isFastFlinging && speed < 650 {
                    isFastFlinging = false
                    flushVisiblePendingImages()
                }
            }
            lastClipY = clip.origin.y
            lastBoundsTime = now

            positionOverlayHosts()

            let scrollY = clip.origin.y + topBarHeight
            let pinned = parent.hasHero ? (scrollY >= stickyNaturalY - 2) : (scrollY > 4)
            if lastPinned != pinned {
                lastPinned = pinned
                parent.onPinnedChange(pinned)
            }

            let deep = scrollY > 140
            if lastDeep != deep {
                lastDeep = deep
                parent.onDeepChange(deep)
            }

            let docH = max(collectionView.bounds.height, flowLayout.collectionViewContentSize.height)
            if let lastID = cards.last?.item.id, clip.maxY >= docH - 900, lastID != lastNearEndID {
                lastNearEndID = lastID
                parent.onReachBottom(lastID)
            }
        }

        private func clearAllVisibleHovers() {
            for item in collectionView.visibleItems() {
                (item as? ExplorePosterCollectionItem)?.clearHoverImmediately()
            }
        }

        private func flushVisiblePendingImages() {
            for item in collectionView.visibleItems() {
                (item as? ExplorePosterCollectionItem)?.loadPendingImageIfNeeded()
            }
        }

        // MARK: - NSCollectionViewPrefetching

        func collectionView(_ collectionView: NSCollectionView, prefetchItemsAt indexPaths: [IndexPath]) {
            guard !isFastFlinging else { return }
            let targetSize = CGSize(width: 360, height: 540)
            for ip in indexPaths where ip.item < cards.count && prefetchOps[ip] == nil {
                guard let poster = cards[ip.item].item.poster, !poster.isEmpty else { continue }
                if CinemaImageLoader.fastCachedCGImage(candidates: [poster], targetPixelSize: targetSize) != nil {
                    continue
                }
                guard let url = CinemaImageBridge.shared.url(poster) else { continue }
                let ctx = CinemaImageLoader.sdContext(for: url, targetPixelSize: targetSize)
                let op = SDWebImageManager.shared.loadImage(
                    with: url,
                    options: [.retryFailed, .avoidDecodeImage, .lowPriority],
                    context: ctx,
                    progress: nil
                ) { [weak self] img, _, _, _, finished, _ in
                    guard finished else { return }
                    self?.prefetchOps.removeValue(forKey: ip)
                    if let img {
                        CinemaImageLoader.decodeMetalReadyCGImageAsync(from: img, rawKey: poster, targetPixelSize: targetSize) { _ in }
                    }
                }
                if let op { prefetchOps[ip] = op }
            }
        }

        func collectionView(_ collectionView: NSCollectionView, cancelPrefetchingForItemsAt indexPaths: [IndexPath]) {
            for ip in indexPaths {
                prefetchOps.removeValue(forKey: ip)?.cancel()
            }
        }

        private func cancelAllPrefetches() {
            prefetchOps.values.forEach { $0.cancel() }
            prefetchOps.removeAll()
        }

        // MARK: - NSCollectionViewDataSource

        func numberOfSections(in collectionView: NSCollectionView) -> Int { 1 }

        func collectionView(_ collectionView: NSCollectionView, numberOfItemsInSection section: Int) -> Int {
            cards.count
        }

        func collectionView(_ collectionView: NSCollectionView, itemForRepresentedObjectAt indexPath: IndexPath) -> NSCollectionViewItem {
            let item = collectionView.makeItem(withIdentifier: cellID, for: indexPath) as! ExplorePosterCollectionItem
            bindItem(item, data: cards[indexPath.item])
            return item
        }

        private func configureVisibleItem(at indexPath: IndexPath) {
            guard indexPath.item < cards.count,
                  let item = collectionView.item(at: indexPath) as? ExplorePosterCollectionItem
            else { return }
            bindItem(item, data: cards[indexPath.item])
        }

        private func bindItem(_ cell: ExplorePosterCollectionItem, data: ExploreWallCardData) {
            cell.configure(
                data: data,
                deferMissLoad: isFastFlinging,
                canHover: { [weak self] in !(self?.isLiveScrolling ?? false) },
                onOpen: { [weak self] work in self?.parent.onOpen(work) },
                onHover: { [weak self] work in
                    guard let self, !self.isLiveScrolling else { return }
                    self.anticipateTask?.cancel()
                    self.anticipateTask = Task { @MainActor [weak self] in
                        try? await Task.sleep(for: .milliseconds(160))
                        guard !Task.isCancelled, let self, !self.isLiveScrolling else { return }
                        self.parent.onAnticipate(work)
                    }
                    if !self.lastDeep {
                        self.heroHoverTask?.cancel()
                        self.heroHoverTask = Task { @MainActor [weak self] in
                            try? await Task.sleep(for: .milliseconds(260))
                            guard !Task.isCancelled, let self, !self.isLiveScrolling, !self.lastDeep else { return }
                            self.parent.onHoverFeatured(work)
                        }
                    }
                },
                onCancelHover: { [weak self] in
                    self?.anticipateTask?.cancel()
                    self?.heroHoverTask?.cancel()
                },
                buildMenu: { [weak self] work in
                    self?.makeContextMenu(for: work) ?? NSMenu()
                }
            )
        }

        private func makeContextMenu(for item: ExploreTitle) -> NSMenu {
            let menu = NSMenu()
            if let eid = item.embyId, !eid.isEmpty {
                menu.addItem(ClosureMenuItem(title: "打开影库详情") { [weak self] in
                    self?.parent.onOpenLibrary(eid)
                })
            }
            menu.addItem(ClosureMenuItem(title: "查看探索详情与入库") { [weak self] in
                self?.parent.onOpen(item)
            })
            menu.addItem(.separator())
            menu.addItem(ClosureMenuItem(title: "问虹夏聊聊这部") { [weak self] in
                self?.parent.onAskNijika(item)
            })
            return menu
        }
    }
}

private final class ExplorePosterCollectionItem: NSCollectionViewItem {
    private let cardView = ExploreCardNSView()

    override func loadView() {
        view = cardView
    }

    override func prepareForReuse() {
        super.prepareForReuse()
        cardView.resetForReuse()
    }

    func clearHoverImmediately() {
        cardView.setHovered(false)
    }

    func loadPendingImageIfNeeded() {
        cardView.loadPendingImageIfNeeded()
    }

    func configure(
        data: ExploreWallCardData,
        deferMissLoad: Bool,
        canHover: @escaping () -> Bool,
        onOpen: @escaping (ExploreTitle) -> Void,
        onHover: @escaping (ExploreTitle) -> Void,
        onCancelHover: @escaping () -> Void,
        buildMenu: @escaping (ExploreTitle) -> NSMenu
    ) {
        cardView.configure(
            data: data,
            deferMissLoad: deferMissLoad,
            canHover: canHover,
            onOpen: onOpen,
            onHover: onHover,
            onCancelHover: onCancelHover,
            buildMenu: buildMenu
        )
    }
}

private final class ExploreCardNSView: NSView {
    private let artView = FastArtworkLayerView(fallbackSymbol: "film")
    private let borderLayer = CALayer()
    private let inLibraryLayer = CALayer()
    private let ratingLayer = CALayer()
    private let titleLabel = NSTextField(labelWithString: "")
    private let metaLabel = NSTextField(labelWithString: "")

    private var work: ExploreTitle?
    private var lastCardData: ExploreWallCardData?
    private var canHover: (() -> Bool)?
    private var onOpen: ((ExploreTitle) -> Void)?
    private var onHover: ((ExploreTitle) -> Void)?
    private var onCancelHover: (() -> Void)?
    private var buildMenu: ((ExploreTitle) -> NSMenu)?
    private var hovered = false
    private var pressedInside = false
    private var ratingPillSize: CGSize = .zero
    private var inLibraryPillSize: CGSize = .zero
    private var lastRatingKey: String = ""
    private var lastTrackingBounds: NSRect = .zero

    override var isFlipped: Bool { true }
    override var acceptsFirstResponder: Bool { false }

    override init(frame: NSRect) {
        super.init(frame: frame)
        wantsLayer = true
        layerContentsRedrawPolicy = .onSetNeedsDisplay

        addSubview(artView)

        borderLayer.cornerRadius = 12
        borderLayer.cornerCurve = .continuous
        borderLayer.borderWidth = 0.5
        borderLayer.borderColor = NSColor.white.withAlphaComponent(0.07).cgColor
        artView.layer?.addSublayer(borderLayer)

        inLibraryLayer.contentsScale = 2.0
        inLibraryLayer.contentsGravity = .resizeAspect
        inLibraryLayer.isHidden = true
        if let (img, sz) = CinemaRatingPillRenderer.inLibraryPill() {
            inLibraryLayer.contents = img
            inLibraryPillSize = sz
        }
        artView.layer?.addSublayer(inLibraryLayer)

        ratingLayer.contentsScale = 2.0
        ratingLayer.contentsGravity = .resizeAspect
        ratingLayer.isHidden = true
        artView.layer?.addSublayer(ratingLayer)

        titleLabel.font = .systemFont(ofSize: 13.5, weight: .semibold)
        titleLabel.textColor = NSColor(srgbRed: 0.953, green: 0.941, blue: 0.918, alpha: 0.92)
        titleLabel.lineBreakMode = .byTruncatingTail
        addSubview(titleLabel)

        metaLabel.font = .systemFont(ofSize: 11.5, weight: .regular)
        metaLabel.textColor = NSColor(srgbRed: 0.953, green: 0.941, blue: 0.918, alpha: 0.68)
        metaLabel.lineBreakMode = .byTruncatingTail
        addSubview(metaLabel)
    }
    required init?(coder: NSCoder) { fatalError() }

    func resetForReuse() {
        work = nil
        lastCardData = nil
        pressedInside = false
        alphaValue = 1.0
        setHovered(false)
        artView.resetForReuse()
    }

    func loadPendingImageIfNeeded() {
        artView.loadPendingIfNeeded()
    }

    func configure(
        data: ExploreWallCardData,
        deferMissLoad: Bool,
        canHover: @escaping () -> Bool,
        onOpen: @escaping (ExploreTitle) -> Void,
        onHover: @escaping (ExploreTitle) -> Void,
        onCancelHover: @escaping () -> Void,
        buildMenu: @escaping (ExploreTitle) -> NSMenu
    ) {
        self.work = data.item
        self.lastCardData = data
        self.canHover = canHover
        self.onOpen = onOpen
        self.onHover = onHover
        self.onCancelHover = onCancelHover
        self.buildMenu = buildMenu

        artView.load(
            candidates: [data.item.poster],
            targetPixelSize: CGSize(width: 360, height: 540),
            deferIfMiss: deferMissLoad
        )

        if titleLabel.stringValue != data.item.title {
            titleLabel.stringValue = data.item.title
            titleLabel.toolTip = data.item.title
        }
        if metaLabel.stringValue != data.metaLine {
            metaLabel.stringValue = data.metaLine
            metaLabel.toolTip = data.metaLine
        }

        let showInLib = (data.item.embyId != nil)
        let ratingKey = "\(data.primaryScore ?? "")|\(data.doubanLabel ?? "")"
        let ratingChanged = (ratingKey != lastRatingKey)
        if inLibraryLayer.isHidden == showInLib || ratingChanged {
            CATransaction.begin()
            CATransaction.setDisableActions(true)
            inLibraryLayer.isHidden = !showInLib
            if ratingChanged {
                lastRatingKey = ratingKey
                if let (img, sz) = CinemaRatingPillRenderer.cachedRatingPill(primary: data.primaryScore, douban: data.doubanLabel) {
                    ratingLayer.contents = img
                    ratingPillSize = sz
                    ratingLayer.isHidden = false
                } else {
                    ratingLayer.contents = nil
                    ratingPillSize = .zero
                    ratingLayer.isHidden = true
                }
            }
            CATransaction.commit()
        }
        needsLayout = true
    }

    override func layout() {
        super.layout()
        let w = bounds.width
        let artH = round(w * 3.0 / 2.0)
        let artRect = NSRect(x: 0, y: 0, width: w, height: artH)
        if artView.frame != artRect { artView.frame = artRect }

        CATransaction.begin()
        CATransaction.setDisableActions(true)
        borderLayer.frame = artView.bounds
        if !inLibraryLayer.isHidden {
            let iw = inLibraryPillSize.width
            let ih = inLibraryPillSize.height
            inLibraryLayer.frame = NSRect(x: w - iw - 7, y: 7, width: iw, height: ih)
        }
        if !ratingLayer.isHidden {
            let maxW = max(36, w - 14)
            if ratingPillSize.width > maxW, let cardData = lastCardData {
                if let (img, sz) = CinemaRatingPillRenderer.cachedRatingPill(primary: cardData.primaryScore, douban: cardData.doubanLabel, compact: true) {
                    ratingLayer.contents = img
                    ratingPillSize = sz
                }
            }
            let pillW = min(maxW, round(ratingPillSize.width))
            let pillH = round(ratingPillSize.height)
            ratingLayer.frame = NSRect(x: 7, y: artH - pillH - 7, width: pillW, height: pillH)
        }
        CATransaction.commit()

        titleLabel.frame = NSRect(x: 2, y: artH + 7, width: max(0, w - 4), height: 18)
        metaLabel.frame = NSRect(x: 2, y: artH + 26, width: max(0, w - 4), height: 15)
    }

    func setHovered(_ on: Bool) {
        guard hovered != on else { return }
        hovered = on
        CATransaction.begin()
        CATransaction.setDisableActions(true)
        borderLayer.borderWidth = on ? 1.0 : 0.5
        borderLayer.borderColor = NSColor.white.withAlphaComponent(on ? 0.36 : 0.07).cgColor
        CATransaction.commit()
        titleLabel.textColor = on ? .white : NSColor(srgbRed: 0.953, green: 0.941, blue: 0.918, alpha: 0.92)
    }

    override func updateTrackingAreas() {
        super.updateTrackingAreas()
        guard bounds != lastTrackingBounds else { return }
        lastTrackingBounds = bounds
        trackingAreas.forEach(removeTrackingArea)
        addTrackingArea(NSTrackingArea(rect: bounds, options: [.mouseEnteredAndExited, .activeInKeyWindow], owner: self))
    }

    override func mouseEntered(with event: NSEvent) {
        guard canHover?() ?? true else { return }
        setHovered(true)
        if let w = work { onHover?(w) }
    }

    override func mouseExited(with event: NSEvent) {
        setHovered(false)
        pressedInside = false
        alphaValue = 1.0
        onCancelHover?()
    }

    override func mouseDown(with event: NSEvent) {
        pressedInside = true
        alphaValue = 0.88
    }

    override func mouseUp(with event: NSEvent) {
        let inside = pressedInside && bounds.contains(convert(event.locationInWindow, from: nil))
        pressedInside = false
        alphaValue = 1.0
        if inside, let w = work { onOpen?(w) }
    }

    override func menu(for event: NSEvent) -> NSMenu? {
        guard let w = work else { return nil }
        return buildMenu?(w)
    }
}

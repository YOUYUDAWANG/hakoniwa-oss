import AppKit
import QuartzCore
import SDWebImage
import SwiftUI

/// 隔离滚动阶段的可观察小对象：仅 Backdrop、顶栏幕布与吸顶页签观察它，滚屏全程零触发 `PosterWallView.body` 与 `updateNSView`。
@MainActor
@Observable
final class WallScrollState {
    var isBackdropDeep = false
    var scrollProgress: Double = 0
    var isHeaderPinned = false
    var columnCount: Int = 6
    var isHeroVisible = true
}

/// 原生 AppKit 120fps 回收池海报墙（对标 macOS Apple TV.app / Photos.app 架构）：
/// - `NSScrollView` + `NSCollectionView` 真细胞复用池 + `NSCollectionViewPrefetching` 提前预解码；
/// - 后台 `CGContext` 预解码为 Metal 原生 BGRA8888 `CGImage`，主线程 `CALayer.contents = cgImage` 零拷贝直达 GPU；
/// - 高速甩屏速度门控（`>1400 pt/s`）：命中内存的 `CGImage` 立刻出图，未命中暂缓发盘/发网，减速或停手立刻批量补齐，彻底消灭甩屏突发解码卡顿；
/// - 同步 `boundsDidChange` 零 `Task` 分配、零 `NSTrackingArea` 重建、零 `intrinsicContentSize` 测量、零 `NSHostingView.rootView` 重写。
struct PosterCollectionWall<HeroContent: View, HeaderContent: View, FooterContent: View>: NSViewRepresentable {
    let cards: [CinemaCard]
    let wideMode: Bool
    let showKindLabel: Bool
    let showHero: Bool
    let posterScale: Double
    let hasFooter: Bool
    let resetScrollToken: Int
    let focusedCardID: String?
    let scrollState: WallScrollState
    let makeHeroView: () -> HeroContent
    let makeStickyHeaderView: () -> HeaderContent
    let makeFooterView: () -> FooterContent
    let onOpenDetail: (CinemaCard) -> Void
    let onPlayPrimary: (CinemaCard) -> Void
    let onPlayDirect: (CinemaCard, Bool) -> Void
    let onTogglePlayed: (CinemaCard) -> Void
    let onHideContinue: (CinemaCard) -> Void
    let onAskNijika: (CinemaCard) -> Void
    let onDwell: (CinemaCard) -> Void
    let onHoverHero: (CinemaCard) -> Void
    let onCancelHover: () -> Void
    let onReachBottom: () -> Void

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
        private var posterItemID: NSUserInterfaceItemIdentifier { NSUserInterfaceItemIdentifier("CinemaPosterItem") }
        private var continueItemID: NSUserInterfaceItemIdentifier { NSUserInterfaceItemIdentifier("CinemaContinueItem") }

        private var parent: PosterCollectionWall
        private let scrollView = NSScrollView()
        private let collectionView = NSCollectionView()
        private let flowLayout = CinemaPosterFlowLayout()

        // 三个宿主视图在 makeNSView 仅构建一次，内部自观察 @Environment(CinemaStore) / WallScrollState，updateNSView 永不重写 rootView！
        private let heroHost: NSHostingView<HeroContent>
        private let stickyHost: NSHostingView<HeaderContent>
        private let footerHost: NSHostingView<FooterContent>

        private var cards: [CinemaCard] = []
        private var lastCardIDs: [String] = []
        private var lastCardsFingerprint: Int = 0
        private var lastWideMode = false
        private var lastShowHero = true
        private var lastHasFooter = false
        private var lastPosterScale: Double = 1.0
        private var lastResetToken = -1
        private var lastFocusedCardID: String?
        private var lastWidth: CGFloat = 0

        // 实时滚动与甩屏速度追踪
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

        private let topBarHeight: CGFloat = 56
        private let stickyHeight: CGFloat = 54
        private let heroHeight: CGFloat = 346
        private let footerHeight: CGFloat = 68

        init(parent: PosterCollectionWall) {
            self.parent = parent
            self.heroHost = NSHostingView(rootView: parent.makeHeroView())
            self.stickyHost = NSHostingView(rootView: parent.makeStickyHeaderView())
            self.footerHost = NSHostingView(rootView: parent.makeFooterView())
            super.init()
        }

        deinit {
            [boundsObserver, startScrollObserver, endScrollObserver, resizeObserver]
                .compactMap { $0 }
                .forEach { NotificationCenter.default.removeObserver($0) }
        }

        private var stickyNaturalY: CGFloat {
            parent.showHero ? heroHeight : 8
        }

        private static func fingerprint(of cards: [CinemaCard]) -> Int {
            var h = Hasher()
            h.combine(cards.count)
            for c in cards {
                h.combine(c.id)
                h.combine(c.displayTitle)
                h.combine(c.displayScore)
                h.combine(c.douban?.label)
                h.combine(c.poster)
                h.combine(c.still)
                h.combine(c.progress.played)
                h.combine(Int(c.progress.percent.rounded()))
                h.combine(c.unplayed ?? -1)
            }
            return h.finalize()
        }

        func buildScrollView() -> NSScrollView {
            scrollView.drawsBackground = false
            scrollView.borderType = .noBorder
            scrollView.hasVerticalScroller = true
            scrollView.hasHorizontalScroller = false
            scrollView.scrollerStyle = .overlay
            scrollView.autohidesScrollers = true
            scrollView.automaticallyAdjustsContentInsets = false
            scrollView.contentInsets = NSEdgeInsets(top: topBarHeight, left: 0, bottom: 0, right: 0)
            scrollView.scrollerInsets = NSEdgeInsets(top: topBarHeight, left: 0, bottom: 0, right: 0)
            scrollView.contentView.postsBoundsChangedNotifications = true
            scrollView.contentView.postsFrameChangedNotifications = true

            flowLayout.minimumInteritemSpacing = 16
            flowLayout.minimumLineSpacing = 24
            flowLayout.sectionHeadersPinToVisibleBounds = false

            collectionView.wantsLayer = true
            collectionView.collectionViewLayout = flowLayout
            collectionView.backgroundColors = [.clear]
            collectionView.isSelectable = false
            collectionView.allowsMultipleSelection = false
            collectionView.dataSource = self
            collectionView.delegate = self
            collectionView.prefetchDataSource = self
            collectionView.register(PosterCollectionItem.self, forItemWithIdentifier: posterItemID)
            collectionView.register(ContinueStillCollectionItem.self, forItemWithIdentifier: continueItemID)

            heroHost.wantsLayer = true
            heroHost.layer?.backgroundColor = NSColor.clear.cgColor
            collectionView.addSubview(heroHost)

            footerHost.wantsLayer = true
            footerHost.layer?.backgroundColor = NSColor.clear.cgColor
            collectionView.addSubview(footerHost)

            scrollView.documentView = collectionView

            // 吸顶页签栏直接挂在 scrollView 顶层：既视觉置顶又永远优先命中点击
            stickyHost.wantsLayer = true
            stickyHost.layer?.backgroundColor = NSColor.clear.cgColor
            scrollView.addSubview(stickyHost)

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
                    self.dwell?.cancel()
                    self.parent.onCancelHover()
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
                    self.refreshHoverUnderPointer()
                }
            }

            update(with: parent)
            return scrollView
        }

        func update(with newParent: PosterCollectionWall) {
            self.parent = newParent
            heroHost.isHidden = !newParent.showHero
            footerHost.isHidden = !newParent.hasFooter

            let fp = Self.fingerprint(of: newParent.cards)
            let layoutChanged = (lastWideMode != newParent.wideMode)
                || (lastShowHero != newParent.showHero)
                || (lastHasFooter != newParent.hasFooter)
                || (abs(lastPosterScale - newParent.posterScale) > 0.005)

            if layoutChanged || fp != lastCardsFingerprint {
                let newIDs = newParent.cards.map(\.id)
                let isAppendOnly = !layoutChanged
                    && !lastCardIDs.isEmpty
                    && newIDs.count > lastCardIDs.count
                    && Array(newIDs.prefix(lastCardIDs.count)) == lastCardIDs

                cards = newParent.cards
                lastCardsFingerprint = fp
                lastWideMode = newParent.wideMode
                lastShowHero = newParent.showHero
                lastHasFooter = newParent.hasFooter
                lastPosterScale = newParent.posterScale

                if layoutChanged {
                    cancelAllPrefetches()
                    updateFlowMetrics(force: true)
                    lastCardIDs = newIDs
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
                    collectionView.reloadData()
                }
            }

            if lastResetToken != newParent.resetScrollToken {
                lastResetToken = newParent.resetScrollToken
                scrollToTop()
            }
            if lastFocusedCardID != newParent.focusedCardID {
                lastFocusedCardID = newParent.focusedCardID
                updateKeyboardFocusHighlight(scrollIntoView: true)
            }
            positionOverlayHosts()
        }

        private func updateKeyboardFocusHighlight(scrollIntoView: Bool) {
            let targetID = parent.focusedCardID
            for ip in collectionView.indexPathsForVisibleItems() where ip.item < cards.count {
                let isFocused = (targetID != nil && cards[ip.item].id == targetID)
                if let cell = collectionView.item(at: ip) as? CinemaWallCellProtocol {
                    cell.setKeyboardFocused(isFocused)
                }
            }
            if scrollIntoView, let targetID, let idx = cards.firstIndex(where: { $0.id == targetID }) {
                let ip = IndexPath(item: idx, section: 0)
                collectionView.scrollToItems(at: [ip], scrollPosition: [.nearestHorizontalEdge, .centeredVertically])
                handleScrollChanged()
            }
        }

        private func scrollToTop() {
            isFastFlinging = false
            let origin = NSPoint(x: 0, y: -topBarHeight)
            scrollView.contentView.scroll(to: origin)
            scrollView.reflectScrolledClipView(scrollView.contentView)
            handleScrollChanged()
        }

        private func handleWidthChangedIfNeeded() {
            let w = scrollView.contentView.bounds.width
            guard w > 120, abs(w - lastWidth) > 1 else { return }
            updateFlowMetrics(force: true)
            positionOverlayHosts()
        }

        private func updateFlowMetrics(force: Bool) {
            let rawW = scrollView.contentView.bounds.width
            let w = rawW > 120 ? rawW : 960
            guard force || abs(w - lastWidth) > 1 else { return }
            lastWidth = w
            let gutter = CinemaTheme.gutter
            let availW = max(320, w - gutter * 2)
            let spacing: CGFloat = parent.wideMode ? 18 : 16
            let targetMinW: CGFloat = parent.wideMode ? round(256 * parent.posterScale) : round(154 * parent.posterScale)
            let cols = max(2, Int(floor((availW + spacing) / (targetMinW + spacing))))
            if parent.scrollState.columnCount != cols {
                parent.scrollState.columnCount = cols
            }
            let itemW = floor((availW - spacing * CGFloat(cols - 1)) / CGFloat(cols))
            let artH = parent.wideMode ? round(itemW * 9.0 / 16.0) : round(itemW * 3.0 / 2.0)
            let itemH = artH + 9 + 38

            flowLayout.minimumInteritemSpacing = spacing
            flowLayout.minimumLineSpacing = 24
            flowLayout.itemSize = NSSize(width: itemW, height: itemH)
            let topInset = stickyNaturalY + stickyHeight + 14
            let bottomInset: CGFloat = parent.hasFooter ? (footerHeight + 48) : 64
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
            if parent.showHero {
                let targetHero = NSRect(x: 0, y: 0, width: w, height: heroHeight)
                if heroHost.frame != targetHero { heroHost.frame = targetHero }
                // Hero 滚入顶栏前平滑淡出并隐藏，彻底杜绝年份和播放/选集按钮穿帮到左上角窗控与页签胶囊背后
                let fadeStart: CGFloat = 70
                let fadeEnd: CGFloat = 200
                let alpha = max(0, min(1, 1 - (scrollY - fadeStart) / (fadeEnd - fadeStart)))
                if abs(heroHost.alphaValue - alpha) > 0.005 {
                    heroHost.alphaValue = alpha
                }
                heroHost.isHidden = alpha <= 0.01
                let heroVis = !heroHost.isHidden
                if parent.scrollState.isHeroVisible != heroVis {
                    parent.scrollState.isHeroVisible = heroVis
                }
            } else {
                heroHost.isHidden = true
                if parent.scrollState.isHeroVisible {
                    parent.scrollState.isHeroVisible = false
                }
            }
            let stickyInScrollY = max(topBarHeight, topBarHeight + stickyNaturalY - scrollY)
            let targetSticky = NSRect(x: 0, y: stickyInScrollY, width: w, height: stickyHeight)
            if stickyHost.frame != targetSticky { stickyHost.frame = targetSticky }

            if parent.hasFooter {
                let docH = max(collectionView.bounds.height, flowLayout.collectionViewContentSize.height)
                let targetFooter = NSRect(x: 0, y: max(stickyNaturalY + stickyHeight + 40, docH - footerHeight - 28), width: w, height: footerHeight)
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
            let deep = scrollY > 140
            let pinned = scrollY >= (stickyNaturalY - 2)
            if parent.scrollState.isBackdropDeep != deep {
                parent.scrollState.isBackdropDeep = deep
            }
            if parent.scrollState.isHeaderPinned != pinned {
                parent.scrollState.isHeaderPinned = pinned
            }

            let docH = max(collectionView.bounds.height, flowLayout.collectionViewContentSize.height)
            if !cards.isEmpty && (clip.maxY >= docH - 650) {
                parent.onReachBottom()
            }
        }

        private func clearAllVisibleHovers() {
            for item in collectionView.visibleItems() {
                (item as? CinemaWallCellProtocol)?.clearHoverImmediately()
            }
        }

        private func refreshHoverUnderPointer() {
            guard !isLiveScrolling, let win = scrollView.window, win.isKeyWindow else { return }
            let winPt = win.mouseLocationOutsideOfEventStream
            let stickyPt = stickyHost.convert(winPt, from: nil)
            if !stickyHost.isHidden && stickyHost.bounds.contains(stickyPt) { return }
            let clipPt = scrollView.contentView.convert(winPt, from: nil)
            guard scrollView.contentView.bounds.contains(clipPt) else { return }
            for item in collectionView.visibleItems() {
                let pt = item.view.convert(winPt, from: nil)
                if item.view.bounds.contains(pt) {
                    (item as? CinemaWallCellProtocol)?.applyHoverFromPointer()
                    break
                }
            }
        }

        private func flushVisiblePendingImages() {
            for item in collectionView.visibleItems() {
                (item as? CinemaWallCellProtocol)?.loadPendingImageIfNeeded()
            }
        }

        // MARK: - NSCollectionViewPrefetching（温和滚屏提前预解码下两排，保证进入视口 100% RAM 秒出）

        func collectionView(_ collectionView: NSCollectionView, prefetchItemsAt indexPaths: [IndexPath]) {
            guard !isFastFlinging else { return }
            let targetSize = parent.wideMode ? CGSize(width: 560, height: 315) : CGSize(width: 360, height: 540)
            for ip in indexPaths where ip.item < cards.count && prefetchOps[ip] == nil {
                let card = cards[ip.item]
                let candidates: [String] = (parent.wideMode ? [card.still, card.backdrop, card.poster] : [card.poster, card.still, card.backdrop])
                    .compactMap { ($0?.isEmpty == false) ? $0 : nil }
                guard let first = candidates.first else { continue }
                if CinemaImageLoader.fastCachedCGImage(candidates: candidates, targetPixelSize: targetSize) != nil {
                    continue
                }
                guard let url = CinemaImageBridge.shared.url(first) else { continue }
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
                        CinemaImageLoader.decodeMetalReadyCGImageAsync(from: img, rawKey: first, targetPixelSize: targetSize) { _ in }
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
            let card = cards[indexPath.item]
            if parent.wideMode {
                let item = collectionView.makeItem(withIdentifier: continueItemID, for: indexPath) as! ContinueStillCollectionItem
                bindContinueItem(item, card: card)
                return item
            } else {
                let item = collectionView.makeItem(withIdentifier: posterItemID, for: indexPath) as! PosterCollectionItem
                bindPosterItem(item, card: card)
                return item
            }
        }

        private func configureVisibleItem(at indexPath: IndexPath) {
            guard indexPath.item < cards.count, let item = collectionView.item(at: indexPath) else { return }
            let card = cards[indexPath.item]
            if let p = item as? PosterCollectionItem {
                bindPosterItem(p, card: card)
            } else if let c = item as? ContinueStillCollectionItem {
                bindContinueItem(c, card: card)
            }
        }

        private var dwell: Task<Void, Never>?

        private func scheduleDwell(_ card: CinemaCard, item: NSCollectionViewItem) {
            dwell?.cancel()
            dwell = Task { @MainActor [weak self, weak item] in
                try? await Task.sleep(for: .milliseconds(950))
                guard !Task.isCancelled, let self, !self.isLiveScrolling, let item,
                      let path = self.collectionView.indexPath(for: item),
                      self.cards.indices.contains(path.item), self.cards[path.item].id == card.id,
                      let win = item.view.window, win.isKeyWindow,
                      item.view.visibleRect.contains(item.view.convert(win.mouseLocationOutsideOfEventStream, from: nil))
                else { return }
                self.parent.onDwell(card)
            }
        }

        private func bindPosterItem(_ item: PosterCollectionItem, card: CinemaCard) {
            item.configure(
                card: card,
                showKindLabel: parent.showKindLabel,
                deferMissLoad: isFastFlinging,
                canHover: { [weak self] in self?.isLiveScrolling == false },
                onOpenDetail: { [weak self] c in self?.parent.onOpenDetail(c) },
                onPlay: { [weak self] c in self?.parent.onPlayPrimary(c) },
                onHover: { [weak self, weak item] c in
                    guard let self, let item, !self.isLiveScrolling else { return }
                    self.scheduleDwell(c, item: item)
                    guard !self.parent.scrollState.isBackdropDeep else { return }
                    self.parent.onHoverHero(c)
                },
                onCancelHover: { [weak self] in
                    self?.dwell?.cancel()
                    self?.parent.onCancelHover()
                },
                buildMenu: { [weak self] c in self?.makePosterMenu(for: c) ?? NSMenu() }
            )
            item.setKeyboardFocused(parent.focusedCardID == card.id)
        }

        private func bindContinueItem(_ item: ContinueStillCollectionItem, card: CinemaCard) {
            item.configure(
                card: card,
                deferMissLoad: isFastFlinging,
                canHover: { [weak self] in self?.isLiveScrolling == false },
                onPlay: { [weak self] c in self?.parent.onPlayDirect(c, false) },
                onOpenDetail: { [weak self] c in self?.parent.onOpenDetail(c) },
                onHover: { [weak self, weak item] c in
                    guard let self, let item, !self.isLiveScrolling else { return }
                    self.scheduleDwell(c, item: item)
                    guard !self.parent.scrollState.isBackdropDeep else { return }
                    self.parent.onHoverHero(c)
                },
                onCancelHover: { [weak self] in
                    self?.dwell?.cancel()
                    self?.parent.onCancelHover()
                },
                buildMenu: { [weak self] c in self?.makeContinueMenu(for: c) ?? NSMenu() }
            )
            item.setKeyboardFocused(parent.focusedCardID == card.id)
        }

        private func makePosterMenu(for card: CinemaCard) -> NSMenu {
            let menu = NSMenu()
            menu.addItem(ClosureMenuItem(title: "立即播放") { [weak self] in self?.parent.onPlayPrimary(card) })
            menu.addItem(ClosureMenuItem(title: "详情与选集") { [weak self] in self?.parent.onOpenDetail(card) })
            menu.addItem(.separator())
            menu.addItem(ClosureMenuItem(title: card.progress.played ? "标为未看" : "标为已看") { [weak self] in
                self?.parent.onTogglePlayed(card)
            })
            menu.addItem(ClosureMenuItem(title: "问虹夏聊聊这部") { [weak self] in
                self?.parent.onAskNijika(card)
            })
            return menu
        }

        private func makeContinueMenu(for card: CinemaCard) -> NSMenu {
            let menu = NSMenu()
            menu.addItem(ClosureMenuItem(title: "继续播放") { [weak self] in self?.parent.onPlayDirect(card, false) })
            menu.addItem(ClosureMenuItem(title: "从头播放") { [weak self] in self?.parent.onPlayDirect(card, true) })
            menu.addItem(ClosureMenuItem(title: "查看剧集详情") { [weak self] in self?.parent.onOpenDetail(card) })
            menu.addItem(.separator())
            menu.addItem(ClosureMenuItem(title: card.progress.played ? "标为未看" : "标为已看") { [weak self] in
                self?.parent.onTogglePlayed(card)
            })
            menu.addItem(ClosureMenuItem(title: "从继续观看移出") { [weak self] in
                self?.parent.onHideContinue(card)
            })
            return menu
        }
    }
}

final class CinemaPosterFlowLayout: NSCollectionViewFlowLayout {
    override func shouldInvalidateLayout(forBoundsChange newBounds: NSRect) -> Bool {
        guard let cv = collectionView else { return false }
        return abs(newBounds.width - cv.bounds.width) > 1
    }
}

final class ClosureMenuItem: NSMenuItem {
    private let handler: () -> Void
    init(title: String, handler: @escaping () -> Void) {
        self.handler = handler
        super.init(title: title, action: #selector(invoke), keyEquivalent: "")
        self.target = self
    }
    required init(coder: NSCoder) { fatalError() }
    @objc private func invoke() { handler() }
}

private protocol CinemaWallCellProtocol: AnyObject {
    func clearHoverImmediately()
    func applyHoverFromPointer()
    func loadPendingImageIfNeeded()
    func setKeyboardFocused(_ focused: Bool)
}

// MARK: - 极速 Metal 原生 CGImage 胶囊缓存（片库墙与探索墙共用，零 NSTextField / 零滚动期 CoreText）

@MainActor
enum CinemaRatingPillRenderer {
    private static let ratingFont = NSFont.monospacedDigitSystemFont(ofSize: 11, weight: .semibold)
    private static let ratingCompactFont = NSFont.monospacedDigitSystemFont(ofSize: 10.0, weight: .semibold)
    private static let badgeFont = NSFont.systemFont(ofSize: 10, weight: .semibold)
    private static let ratingWhite = NSColor.white
    private static let ratingAmber = NSColor(srgbRed: 0.910, green: 0.659, blue: 0.286, alpha: 1.0)
    private static let ratingGreen = NSColor(srgbRed: 0.51, green: 0.86, blue: 0.64, alpha: 1.0)
    private static let warmPrimary = NSColor(srgbRed: 0.953, green: 0.941, blue: 0.918, alpha: 0.94)
    private static var ratingPillCache: [String: (CGImage, CGSize)] = [:]
    private static var cachedInLibrary: (CGImage, CGSize)?

    static func cachedRatingPill(primary: String?, douban: String?, compact: Bool = false) -> (CGImage, CGSize)? {
        let key = "\(compact ? "C|" : "")\(primary ?? "")|\(douban ?? "")"
        if let hit = ratingPillCache[key] { return hit }
        let font = compact ? ratingCompactFont : ratingFont
        let attr = NSMutableAttributedString()
        if let s = primary {
            let color = s.hasPrefix("★") ? ratingAmber : ratingWhite
            attr.append(NSAttributedString(string: s, attributes: [.font: font, .foregroundColor: color]))
        }
        if let d = douban {
            let dText = compact ? d.replacingOccurrences(of: "豆瓣 ", with: "豆 ") : d
            if attr.length > 0 {
                attr.append(NSAttributedString(string: compact ? " " : "  ", attributes: [.font: font]))
            }
            attr.append(NSAttributedString(string: dText, attributes: [.font: font, .foregroundColor: ratingGreen]))
        }
        guard attr.length > 0 else { return nil }
        guard let result = renderPill(
            attr: attr,
            padX: compact ? 6.5 : 8.0,
            pillH: 22.0,
            fill: NSColor.black.withAlphaComponent(0.76),
            stroke: NSColor.white.withAlphaComponent(0.14)
        ) else { return nil }
        if ratingPillCache.count > 1024 { ratingPillCache.removeAll(keepingCapacity: true) }
        ratingPillCache[key] = result
        return result
    }

    static func inLibraryPill() -> (CGImage, CGSize)? {
        if let cachedInLibrary { return cachedInLibrary }
        let attr = NSAttributedString(string: "在库", attributes: [.font: badgeFont, .foregroundColor: warmPrimary])
        let built = renderPill(
            attr: attr,
            padX: 7.0,
            pillH: 19.0,
            fill: NSColor(srgbRed: 0.08, green: 0.076, blue: 0.072, alpha: 0.72),
            stroke: NSColor.white.withAlphaComponent(0.16)
        )
        cachedInLibrary = built
        return built
    }

    private static func renderPill(
        attr: NSAttributedString,
        padX: CGFloat,
        pillH: CGFloat,
        fill: NSColor,
        stroke: NSColor
    ) -> (CGImage, CGSize)? {
        let textSize = attr.size()
        let pillW = ceil(textSize.width + padX * 2)
        let scale: CGFloat = 2.0
        let pxW = max(2, Int(pillW * scale))
        let pxH = Int(pillH * scale)
        let cs = CGColorSpaceCreateDeviceRGB()
        let bitmapInfo = CGBitmapInfo.byteOrder32Little.rawValue | CGImageAlphaInfo.premultipliedFirst.rawValue
        guard let ctx = CGContext(
            data: nil, width: pxW, height: pxH, bitsPerComponent: 8, bytesPerRow: 0,
            space: cs, bitmapInfo: bitmapInfo
        ) else { return nil }

        ctx.translateBy(x: 0, y: CGFloat(pxH))
        ctx.scaleBy(x: scale, y: -scale)

        NSGraphicsContext.saveGraphicsState()
        NSGraphicsContext.current = NSGraphicsContext(cgContext: ctx, flipped: true)
        let rect = NSRect(x: 0.25, y: 0.25, width: pillW - 0.5, height: pillH - 0.5)
        let path = NSBezierPath(roundedRect: rect, xRadius: pillH * 0.5, yRadius: pillH * 0.5)
        fill.setFill()
        path.fill()
        stroke.setStroke()
        path.lineWidth = 0.5
        path.stroke()

        let textY = floor((pillH - textSize.height) * 0.5) - 0.5
        attr.draw(at: NSPoint(x: padX, y: textY))
        NSGraphicsContext.restoreGraphicsState()

        guard let cg = ctx.makeImage() else { return nil }
        return (cg, CGSize(width: pillW, height: pillH))
    }
}

// MARK: - 极速 Metal 原生 CGImage 图层（主线程零像素拷贝 + 高速甩屏暂缓未命中）

final class FastArtworkLayerView: NSView {
    private let imgLayer = CALayer()
    private let fallbackIcon = NSImageView()
    private var activeOp: SDWebImageOperation?
    private var activeKey = ""
    private var pendingCandidates: [String] = []
    private var pendingTargetSize: CGSize = .zero
    private var hasPendingDeferredLoad = false

    override var isFlipped: Bool { true }
    override var acceptsFirstResponder: Bool { false }

    init(fallbackSymbol: String) {
        super.init(frame: .zero)
        wantsLayer = true
        layerContentsRedrawPolicy = .onSetNeedsDisplay
        layer?.cornerRadius = 12
        layer?.cornerCurve = .continuous
        layer?.masksToBounds = true
        layer?.backgroundColor = NSColor(srgbRed: 0.114, green: 0.110, blue: 0.102, alpha: 1).cgColor

        imgLayer.contentsGravity = .resizeAspectFill
        imgLayer.masksToBounds = true
        imgLayer.drawsAsynchronously = true
        layer?.addSublayer(imgLayer)

        let cfg = NSImage.SymbolConfiguration(pointSize: 22, weight: .light)
        fallbackIcon.image = NSImage(systemSymbolName: fallbackSymbol, accessibilityDescription: nil)?.withSymbolConfiguration(cfg)
        fallbackIcon.contentTintColor = NSColor(srgbRed: 0.953, green: 0.941, blue: 0.918, alpha: 0.35)
        fallbackIcon.isHidden = true
        addSubview(fallbackIcon)
    }
    required init?(coder: NSCoder) { fatalError() }

    override func layout() {
        super.layout()
        CATransaction.begin()
        CATransaction.setDisableActions(true)
        imgLayer.frame = bounds
        CATransaction.commit()
        fallbackIcon.frame = NSRect(x: (bounds.width - 28) / 2, y: (bounds.height - 28) / 2, width: 28, height: 28)
    }

    func cancelLoad() {
        activeOp?.cancel()
        activeOp = nil
        hasPendingDeferredLoad = false
    }

    func resetForReuse() {
        cancelLoad()
        activeKey = ""
        pendingCandidates = []
        CATransaction.begin()
        CATransaction.setDisableActions(true)
        imgLayer.contents = nil
        CATransaction.commit()
        fallbackIcon.isHidden = true
    }

    func load(candidates: [String?], targetPixelSize: CGSize, deferIfMiss: Bool) {
        let urls = candidates.compactMap { s -> String? in
            guard let s, !s.isEmpty else { return nil }
            return s
        }
        let key = urls.joined(separator: "|")
        if key == activeKey && imgLayer.contents != nil { return }
        cancelLoad()
        activeKey = key
        fallbackIcon.isHidden = true

        guard !urls.isEmpty else {
            imgLayer.contents = nil
            fallbackIcon.isHidden = false
            return
        }

        // O(1) Metal 就绪 CGImage 极速内存命中：即使 10000 pt/s 甩屏也立刻零拷贝出图！
        if let cg = CinemaImageLoader.fastCachedCGImage(candidates: urls, targetPixelSize: targetPixelSize) {
            applyCGImage(cg)
            return
        }

        CATransaction.begin()
        CATransaction.setDisableActions(true)
        imgLayer.contents = nil
        CATransaction.commit()

        if deferIfMiss {
            // 高速甩屏期间暂缓未命中盘/网解码，减速或停手立刻补齐，彻底消灭主线程并发解码峰值
            pendingCandidates = urls
            pendingTargetSize = targetPixelSize
            hasPendingDeferredLoad = true
            return
        }

        loadIndex(0, candidates: urls, key: key, targetPixelSize: targetPixelSize)
    }

    func loadPendingIfNeeded() {
        guard hasPendingDeferredLoad, !pendingCandidates.isEmpty, imgLayer.contents == nil else { return }
        hasPendingDeferredLoad = false
        let urls = pendingCandidates
        let sz = pendingTargetSize
        let key = activeKey
        if let cg = CinemaImageLoader.fastCachedCGImage(candidates: urls, targetPixelSize: sz) {
            applyCGImage(cg)
            return
        }
        loadIndex(0, candidates: urls, key: key, targetPixelSize: sz)
    }

    private func loadIndex(_ idx: Int, candidates: [String], key: String, targetPixelSize: CGSize) {
        guard activeKey == key else { return }
        guard idx < candidates.count else {
            fallbackIcon.isHidden = false
            return
        }
        let raw = candidates[idx]
        guard let url = CinemaImageBridge.shared.url(raw) else {
            loadIndex(idx + 1, candidates: candidates, key: key, targetPixelSize: targetPixelSize)
            return
        }

        let context = CinemaImageLoader.sdContext(for: url, targetPixelSize: targetPixelSize)
        activeOp = SDWebImageManager.shared.loadImage(
            with: url,
            options: [.retryFailed, .avoidDecodeImage, .lowPriority],
            context: context,
            progress: nil
        ) { [weak self] img, _, _, _, finished, _ in
            guard let self, finished, self.activeKey == key else { return }
            if let img {
                CinemaImageLoader.decodeMetalReadyCGImageAsync(from: img, rawKey: raw, targetPixelSize: targetPixelSize) { [weak self] cg in
                    guard let self, self.activeKey == key else { return }
                    if let cg {
                        self.applyCGImage(cg)
                    } else {
                        self.loadIndex(idx + 1, candidates: candidates, key: key, targetPixelSize: targetPixelSize)
                    }
                }
            } else {
                self.loadIndex(idx + 1, candidates: candidates, key: key, targetPixelSize: targetPixelSize)
            }
        }
    }

    private func applyCGImage(_ cg: CGImage) {
        CATransaction.begin()
        CATransaction.setDisableActions(true)
        imgLayer.contents = cg
        CATransaction.commit()
        fallbackIcon.isHidden = true
    }
}

/// 纯轻量圆形点击钮（不分配 NSButtonCell、零焦点抢占）。
private final class FastCircleButton: NSView {
    var onClick: (() -> Void)?
    private let icon = NSImageView()
    private var pressed = false

    override var acceptsFirstResponder: Bool { false }

    init(symbol: String, pointSize: CGFloat, bg: NSColor, size: CGFloat) {
        super.init(frame: NSRect(x: 0, y: 0, width: size, height: size))
        wantsLayer = true
        layer?.cornerRadius = size / 2
        layer?.backgroundColor = bg.cgColor
        let cfg = NSImage.SymbolConfiguration(pointSize: pointSize, weight: .bold)
        icon.image = NSImage(systemSymbolName: symbol, accessibilityDescription: nil)?.withSymbolConfiguration(cfg)
        icon.contentTintColor = .white
        addSubview(icon)
    }
    required init?(coder: NSCoder) { fatalError() }

    override func layout() {
        super.layout()
        icon.frame = bounds
    }

    override func mouseDown(with event: NSEvent) {
        pressed = true
        alphaValue = 0.78
    }
    override func mouseExited(with event: NSEvent) {
        pressed = false
        alphaValue = 1.0
    }
    override func mouseUp(with event: NSEvent) {
        let inside = pressed && bounds.contains(convert(event.locationInWindow, from: nil))
        pressed = false
        alphaValue = 1.0
        if inside { onClick?() }
    }
}

// MARK: - 回收复用：2:3 竖版海报 Cell

private final class PosterCollectionItem: NSCollectionViewItem, CinemaWallCellProtocol {
    private var cardView: PosterCardNSView!

    override func loadView() {
        cardView = PosterCardNSView()
        self.view = cardView
    }

    override func prepareForReuse() {
        super.prepareForReuse()
        cardView.resetForReuse()
    }

    func clearHoverImmediately() {
        cardView.setHovered(false, animated: false)
    }

    func applyHoverFromPointer() {
        cardView.applyHoverFromPointer()
    }

    func loadPendingImageIfNeeded() {
        cardView.loadPendingImageIfNeeded()
    }

    func setKeyboardFocused(_ focused: Bool) {
        cardView.setKeyboardFocused(focused)
    }

    func configure(
        card: CinemaCard,
        showKindLabel: Bool,
        deferMissLoad: Bool,
        canHover: @escaping () -> Bool,
        onOpenDetail: @escaping (CinemaCard) -> Void,
        onPlay: @escaping (CinemaCard) -> Void,
        onHover: @escaping (CinemaCard) -> Void,
        onCancelHover: @escaping () -> Void,
        buildMenu: @escaping (CinemaCard) -> NSMenu
    ) {
        cardView.configure(
            card: card,
            showKindLabel: showKindLabel,
            deferMissLoad: deferMissLoad,
            canHover: canHover,
            onOpenDetail: onOpenDetail,
            onPlay: onPlay,
            onHover: onHover,
            onCancelHover: onCancelHover,
            buildMenu: buildMenu
        )
    }
}

private final class PosterCardNSView: NSView {
    private let artView = FastArtworkLayerView(fallbackSymbol: "film")
    private let borderLayer = CALayer()
    private let progressBg = CALayer()
    private let progressFill = CALayer()
    private let badgeBg = CALayer()
    private let badgeLabel = NSTextField(labelWithString: "")
    private let ratingLayer = CALayer()
    private let checkIcon = NSImageView()
    private let playBtn = FastCircleButton(symbol: "play.fill", pointSize: 14, bg: NSColor(srgbRed: 0.851, green: 0.525, blue: 0.196, alpha: 0.94), size: 38)
    private let menuBtn = FastCircleButton(symbol: "ellipsis", pointSize: 11.5, bg: NSColor(srgbRed: 0.08, green: 0.076, blue: 0.072, alpha: 0.72), size: 26)
    private let titleLabel = NSTextField(labelWithString: "")
    private let metaLabel = NSTextField(labelWithString: "")

    private var card: CinemaCard?
    private var canHover: (() -> Bool)?
    private var onOpenDetail: ((CinemaCard) -> Void)?
    private var onPlay: ((CinemaCard) -> Void)?
    private var onHover: ((CinemaCard) -> Void)?
    private var onCancelHover: (() -> Void)?
    private var buildMenu: ((CinemaCard) -> NSMenu)?
    private var hovered = false
    private var pressedInside = false
    private var progressPercent: Double = 0
    private var badgeCharCount: Int = 0
    private var ratingPillSize: CGSize = .zero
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

        progressBg.cornerRadius = 1.75
        progressBg.backgroundColor = NSColor.white.withAlphaComponent(0.28).cgColor
        progressBg.isHidden = true
        progressFill.cornerRadius = 1.75
        progressFill.backgroundColor = NSColor(srgbRed: 0.910, green: 0.659, blue: 0.286, alpha: 1).cgColor
        progressBg.addSublayer(progressFill)
        artView.layer?.addSublayer(progressBg)

        badgeBg.cornerRadius = 10
        badgeBg.cornerCurve = .continuous
        badgeBg.backgroundColor = NSColor(srgbRed: 0.08, green: 0.076, blue: 0.072, alpha: 0.68).cgColor
        badgeBg.borderWidth = 0.5
        badgeBg.borderColor = NSColor.white.withAlphaComponent(0.14).cgColor
        badgeBg.isHidden = true
        artView.layer?.addSublayer(badgeBg)

        badgeLabel.font = .monospacedDigitSystemFont(ofSize: 10.5, weight: .semibold)
        badgeLabel.textColor = NSColor(srgbRed: 0.953, green: 0.941, blue: 0.918, alpha: 0.94)
        badgeLabel.alignment = .center
        badgeLabel.isHidden = true
        artView.addSubview(badgeLabel)

        ratingLayer.contentsScale = 2.0
        ratingLayer.contentsGravity = .resizeAspect
        ratingLayer.isHidden = true
        artView.layer?.addSublayer(ratingLayer)

        let checkCfg = NSImage.SymbolConfiguration(pointSize: 9.5, weight: .bold)
        checkIcon.image = NSImage(systemSymbolName: "checkmark", accessibilityDescription: nil)?.withSymbolConfiguration(checkCfg)
        checkIcon.contentTintColor = NSColor(srgbRed: 0.953, green: 0.941, blue: 0.918, alpha: 0.76)
        checkIcon.isHidden = true
        artView.addSubview(checkIcon)

        playBtn.isHidden = true
        playBtn.toolTip = "立即播放"
        playBtn.onClick = { [weak self] in
            if let c = self?.card { self?.onPlay?(c) }
        }
        artView.addSubview(playBtn)

        menuBtn.isHidden = true
        menuBtn.onClick = { [weak self] in
            guard let self, let c = self.card, let menu = self.buildMenu?(c) else { return }
            menu.popUp(positioning: nil, at: NSPoint(x: 0, y: self.menuBtn.bounds.height + 4), in: self.menuBtn)
            if let win = self.window {
                let pt = self.convert(win.mouseLocationOutsideOfEventStream, from: nil)
                if !self.bounds.contains(pt) {
                    self.setHovered(false)
                    self.onCancelHover?()
                }
            }
        }
        artView.addSubview(menuBtn)

        titleLabel.font = .systemFont(ofSize: 13.5, weight: .semibold)
        titleLabel.textColor = NSColor(srgbRed: 0.953, green: 0.941, blue: 0.918, alpha: 0.92)
        titleLabel.lineBreakMode = .byTruncatingTail
        addSubview(titleLabel)

        metaLabel.font = .systemFont(ofSize: 12, weight: .regular)
        metaLabel.textColor = NSColor(srgbRed: 0.953, green: 0.941, blue: 0.918, alpha: 0.50)
        metaLabel.lineBreakMode = .byTruncatingTail
        addSubview(metaLabel)
    }
    required init?(coder: NSCoder) { fatalError() }

    func resetForReuse() {
        card = nil
        pressedInside = false
        alphaValue = 1.0
        keyboardFocused = false
        setHovered(false, animated: false)
        artView.resetForReuse()
    }

    func applyHoverFromPointer() {
        guard canHover?() ?? true else { return }
        setHovered(true)
        if let c = card { onHover?(c) }
    }

    func loadPendingImageIfNeeded() {
        artView.loadPendingIfNeeded()
    }

    func configure(
        card: CinemaCard,
        showKindLabel: Bool,
        deferMissLoad: Bool,
        canHover: @escaping () -> Bool,
        onOpenDetail: @escaping (CinemaCard) -> Void,
        onPlay: @escaping (CinemaCard) -> Void,
        onHover: @escaping (CinemaCard) -> Void,
        onCancelHover: @escaping () -> Void,
        buildMenu: @escaping (CinemaCard) -> NSMenu
    ) {
        self.card = card
        self.canHover = canHover
        self.onOpenDetail = onOpenDetail
        self.onPlay = onPlay
        self.onHover = onHover
        self.onCancelHover = onCancelHover
        self.buildMenu = buildMenu

        artView.load(candidates: [card.poster, card.still, card.backdrop], targetPixelSize: CGSize(width: 360, height: 540), deferIfMiss: deferMissLoad)

        let title = card.displayTitle
        if titleLabel.stringValue != title { titleLabel.stringValue = title; titleLabel.toolTip = title }

        var parts: [String] = []
        if showKindLabel, let k = card.kindLabel, !k.isEmpty { parts.append(k) }
        if let year = card.year { parts.append(String(year)) }
        if parts.isEmpty, !card.genres.isEmpty { parts.append(card.genres.prefix(2).joined(separator: " / ")) }
        let meta = parts.joined(separator: " · ")
        if metaLabel.stringValue != meta { metaLabel.stringValue = meta; metaLabel.toolTip = meta }

        let primaryScore = card.displayScore
        let doubanText = (card.douban?.label != nil && primaryScore?.contains("豆瓣") != true) ? card.douban?.label : nil
        let ratingKey = "\(primaryScore ?? "")|\(doubanText ?? "")"
        if ratingKey != lastRatingKey {
            lastRatingKey = ratingKey
            CATransaction.begin()
            CATransaction.setDisableActions(true)
            if let (img, sz) = CinemaRatingPillRenderer.cachedRatingPill(primary: primaryScore, douban: doubanText) {
                ratingLayer.contents = img
                ratingPillSize = sz
                ratingLayer.isHidden = false
            } else {
                ratingLayer.contents = nil
                ratingPillSize = .zero
                ratingLayer.isHidden = true
            }
            CATransaction.commit()
        }

        let showProg = card.progress.percent > 0 && !card.progress.played
        progressPercent = showProg ? min(1, max(0, card.progress.percent / 100.0)) : 0
        progressBg.isHidden = !showProg

        if let unp = card.unplayed, unp > 0 {
            let s = "\(unp)"
            badgeCharCount = s.count
            if badgeLabel.stringValue != s { badgeLabel.stringValue = s }
            badgeLabel.isHidden = false
            checkIcon.isHidden = true
            badgeBg.isHidden = false
        } else if card.progress.played {
            badgeCharCount = 0
            badgeLabel.isHidden = true
            checkIcon.isHidden = false
            badgeBg.isHidden = false
        } else {
            badgeCharCount = 0
            badgeLabel.isHidden = true
            checkIcon.isHidden = true
            badgeBg.isHidden = true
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
        if !progressBg.isHidden {
            let pw = max(0, w - 18)
            progressBg.frame = NSRect(x: 9, y: artH - 12.5, width: pw, height: 3.5)
            progressFill.frame = NSRect(x: 0, y: 0, width: pw * CGFloat(progressPercent), height: 3.5)
        }
        if !badgeBg.isHidden {
            let bw: CGFloat = badgeCharCount > 0 ? max(22, CGFloat(badgeCharCount) * 7.5 + 12.0) : 20
            let bx = w - bw - 8
            badgeBg.frame = NSRect(x: bx, y: 8, width: bw, height: 20)
            badgeLabel.frame = NSRect(x: bx, y: 10.5, width: bw, height: 15)
            checkIcon.frame = NSRect(x: bx, y: 8, width: bw, height: 20)
        }
        if !ratingLayer.isHidden {
            let maxW = max(36, w - 14)
            if ratingPillSize.width > maxW, let c = card {
                let primaryScore = c.displayScore
                let doubanText = (c.douban?.label != nil && primaryScore?.contains("豆瓣") != true) ? c.douban?.label : nil
                if let (img, sz) = CinemaRatingPillRenderer.cachedRatingPill(primary: primaryScore, douban: doubanText, compact: true) {
                    ratingLayer.contents = img
                    ratingPillSize = sz
                }
            }
            let pillW = min(maxW, round(ratingPillSize.width))
            let pillH = round(ratingPillSize.height)
            let pillY = progressBg.isHidden ? (artH - pillH - 7) : (artH - 12.5 - pillH - 6)
            ratingLayer.frame = NSRect(x: 7, y: pillY, width: pillW, height: pillH)
        }
        CATransaction.commit()

        // 悬停播放钮居中浮现，绝不遮挡左下角双评分胶囊或右上角未看角标
        playBtn.frame = NSRect(x: round((w - 38) / 2), y: round((artH - 38) / 2), width: 38, height: 38)
        menuBtn.frame = NSRect(x: 8, y: 8, width: 26, height: 26)
        titleLabel.frame = NSRect(x: 2, y: artH + 9, width: max(0, w - 4), height: 18)
        metaLabel.frame = NSRect(x: 2, y: artH + 29, width: max(0, w - 4), height: 16)
    }

    private var keyboardFocused = false

    func setKeyboardFocused(_ on: Bool) {
        guard keyboardFocused != on else { return }
        keyboardFocused = on
        refreshBorderAndChrome()
    }

    func setHovered(_ on: Bool, animated: Bool = true) {
        guard hovered != on else { return }
        hovered = on
        refreshBorderAndChrome(animated: animated)
    }

    private func refreshBorderAndChrome(animated: Bool = true) {
        let lit = hovered || keyboardFocused
        let reduce = !animated || NSWorkspace.shared.accessibilityDisplayShouldReduceMotion
        CATransaction.begin()
        if reduce {
            CATransaction.setDisableActions(true)
        } else {
            CATransaction.setAnimationDuration(0.16)
            CATransaction.setAnimationTimingFunction(CAMediaTimingFunction(name: .easeOut))
        }
        if keyboardFocused && !hovered {
            borderLayer.borderWidth = 1.6
            borderLayer.borderColor = NSColor(srgbRed: 0.910, green: 0.659, blue: 0.286, alpha: 0.90).cgColor
        } else if hovered {
            borderLayer.borderWidth = 1.0
            borderLayer.borderColor = NSColor.white.withAlphaComponent(0.36).cgColor
        } else {
            borderLayer.borderWidth = 0.5
            borderLayer.borderColor = NSColor.white.withAlphaComponent(0.07).cgColor
        }
        if let artLayer = artView.layer {
            let cx = artLayer.bounds.midX
            let cy = artLayer.bounds.midY
            if lit && !reduce {
                var t = CATransform3DIdentity
                t = CATransform3DTranslate(t, cx, cy, 0)
                t = CATransform3DScale(t, 1.026, 1.026, 1)
                t = CATransform3DTranslate(t, -cx, -cy, 0)
                artLayer.transform = t
            } else {
                artLayer.transform = CATransform3DIdentity
            }
        }
        CATransaction.commit()
        playBtn.isHidden = !hovered
        menuBtn.isHidden = !hovered
        titleLabel.textColor = lit ? .white : NSColor(srgbRed: 0.953, green: 0.941, blue: 0.918, alpha: 0.92)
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
        if let c = card { onHover?(c) }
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
        if inside, let c = card { onOpenDetail?(c) }
    }

    override func menu(for event: NSEvent) -> NSMenu? {
        guard let c = card else { return nil }
        return buildMenu?(c)
    }
}

// MARK: - 回收复用：16:9 继续观看剧照 Cell

private final class ContinueStillCollectionItem: NSCollectionViewItem, CinemaWallCellProtocol {
    private var cardView: ContinueCardNSView!

    override func loadView() {
        cardView = ContinueCardNSView()
        self.view = cardView
    }

    override func prepareForReuse() {
        super.prepareForReuse()
        cardView.resetForReuse()
    }

    func clearHoverImmediately() {
        cardView.setHovered(false, animated: false)
    }

    func applyHoverFromPointer() {
        cardView.applyHoverFromPointer()
    }

    func loadPendingImageIfNeeded() {
        cardView.loadPendingImageIfNeeded()
    }

    func setKeyboardFocused(_ focused: Bool) {
        cardView.setKeyboardFocused(focused)
    }

    func configure(
        card: CinemaCard,
        deferMissLoad: Bool,
        canHover: @escaping () -> Bool,
        onPlay: @escaping (CinemaCard) -> Void,
        onOpenDetail: @escaping (CinemaCard) -> Void,
        onHover: @escaping (CinemaCard) -> Void,
        onCancelHover: @escaping () -> Void,
        buildMenu: @escaping (CinemaCard) -> NSMenu
    ) {
        cardView.configure(
            card: card,
            deferMissLoad: deferMissLoad,
            canHover: canHover,
            onPlay: onPlay,
            onOpenDetail: onOpenDetail,
            onHover: onHover,
            onCancelHover: onCancelHover,
            buildMenu: buildMenu
        )
    }
}

private final class ContinueCardNSView: NSView {
    private let artView = FastArtworkLayerView(fallbackSymbol: "play.rectangle")
    private let scrimLayer = CAGradientLayer()
    private let borderLayer = CALayer()
    private let remainBg = CALayer()
    private let remainLabel = NSTextField(labelWithString: "")
    private let progressBg = CALayer()
    private let progressFill = CALayer()
    private let playIcon = FastCircleButton(symbol: "play.fill", pointSize: 17, bg: NSColor(srgbRed: 0.851, green: 0.525, blue: 0.196, alpha: 0.94), size: 46)
    private let menuBtn = FastCircleButton(symbol: "ellipsis", pointSize: 12, bg: NSColor(srgbRed: 0.08, green: 0.076, blue: 0.072, alpha: 0.72), size: 26)
    private let titleLabel = NSTextField(labelWithString: "")
    private let subLabel = NSTextField(labelWithString: "")

    private var card: CinemaCard?
    private var canHover: (() -> Bool)?
    private var onPlay: ((CinemaCard) -> Void)?
    private var onOpenDetail: ((CinemaCard) -> Void)?
    private var onHover: ((CinemaCard) -> Void)?
    private var onCancelHover: (() -> Void)?
    private var buildMenu: ((CinemaCard) -> NSMenu)?
    private var hovered = false
    private var pressedPoint: NSPoint?
    private var progressPercent: Double = 0
    private var remainTextWidth: CGFloat = 0
    private var lastTrackingBounds: NSRect = .zero

    override var isFlipped: Bool { true }
    override var acceptsFirstResponder: Bool { false }

    override init(frame: NSRect) {
        super.init(frame: frame)
        wantsLayer = true
        layerContentsRedrawPolicy = .onSetNeedsDisplay
        addSubview(artView)

        scrimLayer.colors = [NSColor.clear.cgColor, NSColor.black.withAlphaComponent(0.72).cgColor]
        scrimLayer.startPoint = CGPoint(x: 0.5, y: 0.45)
        scrimLayer.endPoint = CGPoint(x: 0.5, y: 1.0)
        artView.layer?.addSublayer(scrimLayer)

        borderLayer.cornerRadius = 12
        borderLayer.cornerCurve = .continuous
        borderLayer.borderWidth = 0.5
        borderLayer.borderColor = NSColor.white.withAlphaComponent(0.08).cgColor
        artView.layer?.addSublayer(borderLayer)

        remainBg.cornerRadius = 9
        remainBg.backgroundColor = NSColor.black.withAlphaComponent(0.56).cgColor
        remainBg.isHidden = true
        artView.layer?.addSublayer(remainBg)

        remainLabel.font = .monospacedDigitSystemFont(ofSize: 11, weight: .semibold)
        remainLabel.textColor = NSColor.white.withAlphaComponent(0.92)
        remainLabel.alignment = .center
        remainLabel.isHidden = true
        artView.addSubview(remainLabel)

        progressBg.cornerRadius = 1.75
        progressBg.backgroundColor = NSColor.white.withAlphaComponent(0.28).cgColor
        progressBg.isHidden = true
        progressFill.cornerRadius = 1.75
        progressFill.backgroundColor = NSColor(srgbRed: 0.910, green: 0.659, blue: 0.286, alpha: 1).cgColor
        progressBg.addSublayer(progressFill)
        artView.layer?.addSublayer(progressBg)

        playIcon.isHidden = true
        playIcon.toolTip = "继续播放"
        playIcon.onClick = { [weak self] in
            if let c = self?.card { self?.onPlay?(c) }
        }
        artView.addSubview(playIcon)

        menuBtn.isHidden = true
        menuBtn.onClick = { [weak self] in
            guard let self, let c = self.card, let menu = self.buildMenu?(c) else { return }
            menu.popUp(positioning: nil, at: NSPoint(x: 0, y: self.menuBtn.bounds.height + 4), in: self.menuBtn)
            if let win = self.window {
                let pt = self.convert(win.mouseLocationOutsideOfEventStream, from: nil)
                if !self.bounds.contains(pt) {
                    self.setHovered(false)
                    self.onCancelHover?()
                }
            }
        }
        artView.addSubview(menuBtn)

        titleLabel.font = .systemFont(ofSize: 13.5, weight: .semibold)
        titleLabel.textColor = NSColor(srgbRed: 0.953, green: 0.941, blue: 0.918, alpha: 0.95)
        titleLabel.lineBreakMode = .byTruncatingTail
        addSubview(titleLabel)

        subLabel.font = .systemFont(ofSize: 12, weight: .regular)
        subLabel.textColor = NSColor(srgbRed: 0.953, green: 0.941, blue: 0.918, alpha: 0.50)
        subLabel.lineBreakMode = .byTruncatingTail
        addSubview(subLabel)
    }
    required init?(coder: NSCoder) { fatalError() }

    func resetForReuse() {
        card = nil
        pressedPoint = nil
        alphaValue = 1.0
        keyboardFocused = false
        setHovered(false, animated: false)
        artView.resetForReuse()
    }

    func applyHoverFromPointer() {
        guard canHover?() ?? true else { return }
        setHovered(true)
        if let c = card { onHover?(c) }
    }

    func loadPendingImageIfNeeded() {
        artView.loadPendingIfNeeded()
    }

    func configure(
        card: CinemaCard,
        deferMissLoad: Bool,
        canHover: @escaping () -> Bool,
        onPlay: @escaping (CinemaCard) -> Void,
        onOpenDetail: @escaping (CinemaCard) -> Void,
        onHover: @escaping (CinemaCard) -> Void,
        onCancelHover: @escaping () -> Void,
        buildMenu: @escaping (CinemaCard) -> NSMenu
    ) {
        self.card = card
        self.canHover = canHover
        self.onPlay = onPlay
        self.onOpenDetail = onOpenDetail
        self.onHover = onHover
        self.onCancelHover = onCancelHover
        self.buildMenu = buildMenu

        artView.load(candidates: [card.still, card.backdrop, card.poster], targetPixelSize: CGSize(width: 560, height: 315), deferIfMiss: deferMissLoad)
        if titleLabel.stringValue != card.displayTitle { titleLabel.stringValue = card.displayTitle; titleLabel.toolTip = card.displayTitle }
        if subLabel.stringValue != card.subtitleLine { subLabel.stringValue = card.subtitleLine; subLabel.toolTip = card.subtitleLine }

        let showProg = card.progress.percent > 0
        progressPercent = showProg ? min(1, max(0, card.progress.percent / 100.0)) : 0
        progressBg.isHidden = !showProg

        if let rem = card.remainText, !rem.isEmpty {
            if remainLabel.stringValue != rem { remainLabel.stringValue = rem }
            remainTextWidth = max(46, CGFloat(rem.count) * 9.5 + 14)
            remainLabel.isHidden = false
            remainBg.isHidden = false
        } else {
            remainTextWidth = 0
            remainLabel.isHidden = true
            remainBg.isHidden = true
        }
        needsLayout = true
    }

    override func layout() {
        super.layout()
        let w = bounds.width
        let artH = round(w * 9.0 / 16.0)
        let artRect = NSRect(x: 0, y: 0, width: w, height: artH)
        if artView.frame != artRect { artView.frame = artRect }

        CATransaction.begin()
        CATransaction.setDisableActions(true)
        scrimLayer.frame = artView.bounds
        borderLayer.frame = artView.bounds
        let progY = artH - 13.5
        if !progressBg.isHidden {
            let pw = max(0, w - 20)
            progressBg.frame = NSRect(x: 10, y: progY, width: pw, height: 3.5)
            progressFill.frame = NSRect(x: 0, y: 0, width: pw * CGFloat(progressPercent), height: 3.5)
        }
        if !remainBg.isHidden {
            let rw = min(max(46, remainTextWidth), max(46, w - 20))
            let ry = progressBg.isHidden ? (artH - 28) : (progY - 24)
            remainBg.frame = NSRect(x: 10, y: ry, width: rw, height: 18)
            remainLabel.frame = NSRect(x: 10, y: ry + 2, width: rw, height: 15)
        }
        CATransaction.commit()

        playIcon.frame = NSRect(x: round((w - 46) / 2), y: round((artH - 46) / 2), width: 46, height: 46)
        menuBtn.frame = NSRect(x: w - 34, y: 8, width: 26, height: 26)
        titleLabel.frame = NSRect(x: 2, y: artH + 9, width: max(0, w - 4), height: 18)
        subLabel.frame = NSRect(x: 2, y: artH + 29, width: max(0, w - 4), height: 16)
    }

    private var keyboardFocused = false

    func setKeyboardFocused(_ on: Bool) {
        guard keyboardFocused != on else { return }
        keyboardFocused = on
        refreshBorderAndChrome()
    }

    func setHovered(_ on: Bool, animated: Bool = true) {
        guard hovered != on else { return }
        hovered = on
        refreshBorderAndChrome(animated: animated)
    }

    private func refreshBorderAndChrome(animated: Bool = true) {
        let lit = hovered || keyboardFocused
        let reduce = !animated || NSWorkspace.shared.accessibilityDisplayShouldReduceMotion
        CATransaction.begin()
        if reduce {
            CATransaction.setDisableActions(true)
        } else {
            CATransaction.setAnimationDuration(0.16)
            CATransaction.setAnimationTimingFunction(CAMediaTimingFunction(name: .easeOut))
        }
        if keyboardFocused && !hovered {
            borderLayer.borderWidth = 1.6
            borderLayer.borderColor = NSColor(srgbRed: 0.910, green: 0.659, blue: 0.286, alpha: 0.90).cgColor
        } else if hovered {
            borderLayer.borderWidth = 1.0
            borderLayer.borderColor = NSColor.white.withAlphaComponent(0.36).cgColor
        } else {
            borderLayer.borderWidth = 0.5
            borderLayer.borderColor = NSColor.white.withAlphaComponent(0.08).cgColor
        }
        if let artLayer = artView.layer {
            let cx = artLayer.bounds.midX
            let cy = artLayer.bounds.midY
            if lit && !reduce {
                var t = CATransform3DIdentity
                t = CATransform3DTranslate(t, cx, cy, 0)
                t = CATransform3DScale(t, 1.024, 1.024, 1)
                t = CATransform3DTranslate(t, -cx, -cy, 0)
                artLayer.transform = t
            } else {
                artLayer.transform = CATransform3DIdentity
            }
        }
        CATransaction.commit()
        playIcon.isHidden = !hovered
        menuBtn.isHidden = !hovered
        titleLabel.textColor = lit ? .white : NSColor(srgbRed: 0.953, green: 0.941, blue: 0.918, alpha: 0.95)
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
        if let c = card { onHover?(c) }
    }

    override func mouseExited(with event: NSEvent) {
        setHovered(false)
        pressedPoint = nil
        alphaValue = 1.0
        onCancelHover?()
    }

    override func mouseDown(with event: NSEvent) {
        pressedPoint = convert(event.locationInWindow, from: nil)
        alphaValue = 0.88
    }

    override func mouseUp(with event: NSEvent) {
        let pt = convert(event.locationInWindow, from: nil)
        let hadPress = pressedPoint != nil
        pressedPoint = nil
        alphaValue = 1.0
        guard hadPress, bounds.contains(pt), let c = card else { return }
        // 恢复继续观看直觉：点击剧照立即续播，点击下方标题区进详情页
        let artH = round(bounds.width * 9.0 / 16.0)
        if pt.y <= artH {
            onPlay?(c)
        } else {
            onOpenDetail?(c)
        }
    }

    override func menu(for event: NSEvent) -> NSMenu? {
        guard let c = card else { return nil }
        return buildMenu?(c)
    }
}

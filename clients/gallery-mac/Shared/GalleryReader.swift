import AppKit

// 多图作品的连续阅读（照 JHenTai 的列表式阅读，设置读网页版那份 reader_*）：
// 左右连续时每页撑满高度、一页挨一页横着排，手指一滑连着走；上下连续时按宽度排、往下滚。
// 用户 2026-11-16：「不要一张一张的放了 我觉得可以学jhentai 那样的方式」；2026-11-18：「看图的话像是jhentai那样就挺成熟了」。
// 滚动、惯性、回弹、捏合缩放都是系统滚动视图自己的。

final class ReaderStrip: NSScrollView {
    private final class Doc: NSView { override var isFlipped: Bool { true } }

    weak var viewer: GalleryViewer?
    var onPage: ((Int) -> Void)?
    var onZoomChange: ((CGFloat) -> Void)?
    var onCanvasTap: ((NSPoint, NSRect) -> Void)?
    private var tapDownLocation: NSPoint?

    private let doc = Doc()
    private var pageLayers: [CALayer] = []
    private var errorLayers: [CATextLayer] = []
    private var aspects: [CGFloat] = []       // 每页的 高 / 宽；没载入前先按作品第一页的比例占位
    private(set) var frames: [CGRect] = []
    private var state: [Int] = []             // 0 没取 1 在取 2 已显示 3 失败（点击或滚回可重试）
    private var tasks: [Int: Task<Void, Never>] = [:]
    private(set) var item: GalleryItem?
    private(set) var vertical = false
    private(set) var rtlHorizontal = false
    private var gap: CGFloat = 6
    private var widthRatio: CGFloat = 1
    private var fitHeight = false
    private(set) var current = 0
    private var laidOut = CGSize.zero
    private var scale: CGFloat = 2
    private var forwarding: Bool?             // 这次手势是不是交给外面（左右连续时往下拉 = 关闭）
    private var accX: CGFloat = 0, accY: CGFloat = 0
    private var fullLoaded = Set<Int>()

    init() {
        super.init(frame: .zero)
        drawsBackground = false
        hasVerticalScroller = false
        hasHorizontalScroller = false
        allowsMagnification = true
        minMagnification = 1
        maxMagnification = 6
        automaticallyAdjustsContentInsets = false
        doc.wantsLayer = true
        documentView = doc
        contentView.postsBoundsChangedNotifications = true
        NotificationCenter.default.addObserver(self, selector: #selector(didScroll), name: NSView.boundsDidChangeNotification, object: contentView)
        NotificationCenter.default.addObserver(self, selector: #selector(didEndMagnify), name: NSScrollView.didEndLiveMagnifyNotification, object: self)
    }
    required init?(coder: NSCoder) { fatalError() }
    deinit { NotificationCenter.default.removeObserver(self) }

    var pageCount: Int { frames.count }
    var isZoomed: Bool { magnification > 1.02 }
    func image(at i: Int) -> CGImage? { i < pageLayers.count ? pageLayers[i].contents.map { $0 as! CGImage } : nil }

    func clear() {
        tasks.values.forEach { $0.cancel() }
        tasks = [:]
        pageLayers.forEach { $0.removeFromSuperlayer() }
        pageLayers = []; errorLayers = []; aspects = []; frames = []; state = []; fullLoaded = []
        item = nil
        magnification = 1
    }

    func show(_ it: GalleryItem, prefs: GalleryPrefs, page: Int, scale: CGFloat, firstPage: CGImage? = nil, rtlHorizontal: Bool = false) {
        clear()
        item = it
        self.scale = scale
        vertical = prefs.readerMode == "scroll"
        self.rtlHorizontal = !vertical && rtlHorizontal
        gap = ["none": 0, "small": 6, "large": 18][prefs.readerGap] ?? 6
        widthRatio = CGFloat(Double(prefs.readerWidth) ?? 100) / 100
        fitHeight = prefs.readerFit == "height"
        // 用不到的那个方向不让它橡皮筋
        verticalScrollElasticity = vertical ? .allowed : .none
        horizontalScrollElasticity = vertical ? .none : .allowed
        let n = it.pageCount
        let a: CGFloat = (it.w > 0 && it.h > 0) ? it.h / it.w : 1.41
        aspects = Array(repeating: a, count: n)
        state = Array(repeating: 0, count: n)
        errorLayers = []
        pageLayers = (0..<n).map { idx in
            let l = CALayer()
            l.contentsGravity = .resizeAspect
            l.backgroundColor = GalleryTheme.tilePlaceholder.cgColor
            l.actions = ["bounds": NSNull(), "position": NSNull(), "contents": NSNull(), "backgroundColor": NSNull()]
            let err = CATextLayer()
            err.string = "第 \(idx + 1) 页加载失败\n点击重试"
            err.fontSize = 13
            err.alignmentMode = .center
            err.isWrapped = true
            err.contentsScale = scale
            err.foregroundColor = GalleryTheme.textSecondary.cgColor
            err.isHidden = true
            err.actions = ["bounds": NSNull(), "position": NSNull(), "hidden": NSNull()]
            l.addSublayer(err)
            errorLayers.append(err)
            doc.layer?.addSublayer(l)
            return l
        }
        if let firstPage, n > 0 { pageLayers[0].contents = firstPage }
        current = min(max(0, page), n - 1)
        relayout(anchor: current, delta: nil)
        updateVisible()
    }

    override func layout() {
        super.layout()
        if bounds.size != laidOut, !isZoomed, !frames.isEmpty { relayout(anchor: current, delta: nil) }
    }

    /// 重新排一遍。delta 是当前页前沿离可见区前沿多远：页的比例变了之后眼前这页不跳
    private func relayout(anchor: Int, delta: CGFloat?) {
        let W = bounds.width, H = bounds.height
        guard W > 0, H > 0, !aspects.isEmpty else { return }
        laidOut = bounds.size
        frames = []
        var docSize = CGSize(width: W, height: H)
        if vertical {
            var y: CGFloat = 0
            for a in aspects {
                var pw = W * widthRatio, ph = pw * a
                if fitHeight { ph = H; pw = min(W, H / a) }   // 一页一屏
                frames.append(CGRect(x: (W - pw) / 2, y: y, width: pw, height: ph))
                y += ph + gap
            }
            let total = y - gap
            if total < H { frames = frames.map { $0.offsetBy(dx: 0, dy: (H - total) / 2) } }
            docSize.height = max(H, total)
        } else {
            var widths: [CGFloat] = []
            var heights: [CGFloat] = []
            for a in aspects {
                // 撑满高度；横图比窗口还宽时收到窗口宽、上下居中，不裁掉
                let pw = min(H / a, W), ph = pw * a
                widths.append(pw)
                heights.append(ph)
            }
            let total = widths.reduce(0, +) + gap * CGFloat(max(0, widths.count - 1))
            docSize.width = max(W, total)
            let leftPad: CGFloat = total < W ? (W - total) / 2 : 0
            if rtlHorizontal {
                // 日漫从右向左排页：第 0 页在最右侧，翻到下一页向左推进。
                var cursorRight = docSize.width - leftPad
                for i in widths.indices {
                    let pw = widths[i], ph = heights[i]
                    cursorRight -= pw
                    frames.append(CGRect(x: cursorRight, y: (H - ph) / 2, width: pw, height: ph))
                    cursorRight -= gap
                }
            } else {
                var x = leftPad
                for i in widths.indices {
                    let pw = widths[i], ph = heights[i]
                    frames.append(CGRect(x: x, y: (H - ph) / 2, width: pw, height: ph))
                    x += pw + gap
                }
            }
        }
        doc.frame = CGRect(origin: .zero, size: docSize)
        CATransaction.begin(); CATransaction.setDisableActions(true)
        for (i, f) in frames.enumerated() {
            pageLayers[i].frame = f
            if i < errorLayers.count {
                let eh: CGFloat = 44
                errorLayers[i].frame = CGRect(x: 16, y: max(0, (f.height - eh) / 2), width: max(0, f.width - 32), height: eh)
            }
        }
        CATransaction.commit()
        let i = min(max(0, anchor), frames.count - 1)
        var o = origin(for: i)
        if let delta { o = vertical ? CGPoint(x: 0, y: frames[i].minY + delta) : CGPoint(x: frames[i].minX + delta, y: 0) }
        contentView.setBoundsOrigin(clamp(o))
        reflectScrolledClipView(contentView)
    }

    private func clamp(_ o: CGPoint) -> CGPoint {
        let v = contentView.bounds.size
        return CGPoint(x: min(max(0, o.x), max(0, doc.frame.width - v.width)), y: min(max(0, o.y), max(0, doc.frame.height - v.height)))
    }

    /// 翻到这一页时滚到哪：横排把这页摆在正中，竖排把这页顶对齐
    private func origin(for i: Int) -> CGPoint {
        let f = frames[i]
        return vertical ? CGPoint(x: 0, y: f.minY) : CGPoint(x: f.midX - bounds.width / 2, y: 0)
    }

    func scrollToPage(_ i: Int, animated: Bool) {
        guard i >= 0, i < frames.count else { return }
        if isZoomed { magnification = 1 }
        let o = clamp(origin(for: i))
        if animated {
            NSAnimationContext.runAnimationGroup { ctx in
                ctx.duration = GalleryMotion.move
                ctx.timingFunction = GalleryMotion.ease
                contentView.animator().setBoundsOrigin(o)
            }
        } else {
            contentView.setBoundsOrigin(o)
        }
        reflectScrolledClipView(contentView)
        setCurrent(i)
        updateVisible(computeCurrent: false)
    }

    /// 上一页 / 下一页；到头了回 false，外面去换上一件 / 下一件
    func step(_ d: Int) -> Bool {
        let t = current + d
        guard t >= 0, t < frames.count else { return false }
        scrollToPage(t, animated: true)
        return true
    }

    /// 竖排时按上下键：滚大半屏
    func scrollByScreen(_ d: Int) {
        var o = contentView.bounds.origin
        o.y += CGFloat(d) * contentView.bounds.height * 0.85
        NSAnimationContext.runAnimationGroup { ctx in
            ctx.duration = GalleryMotion.move
            ctx.timingFunction = GalleryMotion.ease
            contentView.animator().setBoundsOrigin(clamp(o))
        }
        reflectScrolledClipView(contentView)
    }

    func applyTheme() {
        let placeholder = GalleryTheme.tilePlaceholder.cgColor
        CATransaction.begin()
        CATransaction.setDisableActions(true)
        for (i, layer) in pageLayers.enumerated() where i < state.count && state[i] != 2 {
            layer.backgroundColor = placeholder
        }
        for err in errorLayers {
            err.foregroundColor = GalleryTheme.textSecondary.cgColor
        }
        CATransaction.commit()
    }

    func setZoom(to factor: CGFloat, animated: Bool = true) {
        let clamped = min(maxMagnification, max(minMagnification, factor))
        if animated {
            NSAnimationContext.runAnimationGroup({ ctx in
                ctx.duration = GalleryMotion.move
                ctx.timingFunction = GalleryMotion.ease
                self.animator().magnification = clamped
            }, completionHandler: { [weak self] in
                guard let self else { return }
                self.didEndMagnify()
                self.onZoomChange?(self.magnification)
            })
        } else {
            magnification = clamped
            didEndMagnify()
            onZoomChange?(magnification)
        }
    }

    func zoomBy(factor: CGFloat, animated: Bool = true) {
        setZoom(to: magnification * factor, animated: animated)
    }

    func resetZoom(animated: Bool = true) {
        setZoom(to: 1, animated: animated)
    }

    func pan(dx: CGFloat, dy: CGFloat) {
        var o = contentView.bounds.origin
        o.x -= dx / magnification
        o.y -= dy / magnification
        contentView.setBoundsOrigin(contentView.constrainBoundsRect(NSRect(origin: o, size: contentView.bounds.size)).origin)
        reflectScrolledClipView(contentView)
    }

    /// 第 i 页现在在滚动视图自己坐标里的位置（做点开 / 关掉的过渡用）
    func pageRect(_ i: Int) -> NSRect? {
        guard i < frames.count else { return nil }
        return convert(frames[i], from: doc)
    }

    private func setCurrent(_ i: Int) {
        guard i != current else { return }
        current = i
        onPage?(i)
    }

    @objc private func didScroll() { updateVisible() }

    private func updateVisible(computeCurrent: Bool = true) {
        guard !frames.isEmpty else { return }
        let vis = documentVisibleRect
        let near = vis.insetBy(dx: -vis.width * 1.5, dy: -vis.height * 1.5)
        let far = vis.insetBy(dx: -vis.width * 5, dy: -vis.height * 5)
        for (i, f) in frames.enumerated() {
            if state[i] == 0, f.intersects(near) { load(i) }
            else if (state[i] == 2 || state[i] == 3), !f.intersects(far) {
                // 离得很远的页先放掉，长篇不占着几百兆；失败页滚远后也重置状态以便下次滚回自动重试
                pageLayers[i].contents = nil
                if i < errorLayers.count { errorLayers[i].isHidden = true }
                state[i] = 0
                fullLoaded.remove(i)
            }
        }
        guard computeCurrent else { return }
        // 当前页：现在的滚动位置离「翻到第几页时该停的位置」最近的那一页。
        // 页很窄、一屏能放下好几页时，开头和末尾会有几页停在同一个位置：翻页翻到的那页算数；自己滚到头的，开头算第一页、末尾算最后一页。
        let o = vertical ? contentView.bounds.origin.y : contentView.bounds.origin.x
        let stops = frames.indices.map { i -> CGFloat in let c = clamp(origin(for: i)); return vertical ? c.y : c.x }
        let dists = stops.map { abs($0 - o) }
        guard let m = dists.min() else { return }
        if current < dists.count, dists[current] <= m + 1 { return }
        let ties = dists.indices.filter { dists[$0] <= m + 1 }
        let maxO = vertical ? doc.frame.height - contentView.bounds.height : doc.frame.width - contentView.bounds.width
        if let pick = (o >= maxO - 1 ? ties.last : ties.first) { setCurrent(pick) }
    }

    private func load(_ i: Int) {
        guard let it = item, i >= 0, i < pageLayers.count else { return }
        state[i] = 1
        if i < errorLayers.count { errorLayers[i].isHidden = true }
        let path = it.regularURL(page: i)
        let regFallback = i == 0 ? it.regularFallback : ""
        let want = GalleryImages.bucket(max(frames[i].width, frames[i].height, 400) * scale)
        if let hit = GalleryImages.shared.cached(path, maxPixel: want) { place(hit, at: i); return }
        if let under = GalleryImages.shared.anyCached(path) ?? GalleryImages.shared.anyCached(it.thumbURL(page: i))
            ?? (i == 0 ? GalleryImages.shared.anyCached(it.thumb) : nil) {
            pageLayers[i].contents = under
        }
        let key = it.key
        let small = it.thumbURL(page: i)
        let smallFallback = i == 0 ? it.thumbFallback : ""
        if pageLayers[i].contents == nil, small != path {
            // 没有能垫的：先取这一页的小图，不让它空着等大图
            Task { @MainActor [weak self] in
                let img = await GalleryImages.shared.load(small, fallback: smallFallback, maxPixel: 800)
                guard let self, let img, self.item?.key == key, i < self.pageLayers.count, self.state[i] == 1, self.pageLayers[i].contents == nil else { return }
                self.pageLayers[i].contents = img
            }
        }
        tasks[i]?.cancel()
        tasks[i] = Task { @MainActor [weak self] in
            let img = await GalleryImages.shared.load(path, fallback: regFallback, maxPixel: want)
            guard let self, self.item?.key == key, !Task.isCancelled else { return }
            self.tasks[i] = nil
            if let img {
                self.place(img, at: i)
            } else {
                self.state[i] = 3
                if i < self.errorLayers.count, self.pageLayers[i].contents == nil {
                    self.errorLayers[i].isHidden = false
                }
            }
        }
    }

    func retryFailedPage(at pointInSelf: NSPoint) -> Bool {
        let pInDoc = doc.convert(pointInSelf, from: self)
        for (i, f) in frames.enumerated() where i < state.count && state[i] == 3 && f.contains(pInDoc) {
            state[i] = 0
            load(i)
            return true
        }
        return false
    }

    private func place(_ img: CGImage, at i: Int) {
        guard i < pageLayers.count else { return }
        pageLayers[i].contents = img
        pageLayers[i].backgroundColor = nil
        if i < errorLayers.count { errorLayers[i].isHidden = true }
        state[i] = 2
        let a = CGFloat(img.height) / CGFloat(max(1, img.width))
        if abs(a - aspects[i]) > 0.012, !isZoomed {
            // 这一页的真实比例和占位不一样：重排，眼前这页不动
            let vis = contentView.bounds.origin
            let delta = vertical ? vis.y - frames[current].minY : vis.x - frames[current].minX
            aspects[i] = a
            relayout(anchor: current, delta: delta)
            updateVisible(computeCurrent: false)
        }
    }

    /// 放大看细节时把眼前这几页换成原图
    @objc private func didEndMagnify() {
        onZoomChange?(magnification)
        guard isZoomed, let it = item else { return }
        let vis = documentVisibleRect
        for (i, f) in frames.enumerated() where f.intersects(vis) && !fullLoaded.contains(i) {
            fullLoaded.insert(i)
            let key = it.key
            Task { @MainActor [weak self] in
                let img = await GalleryImages.shared.load(it.fullURL(page: i), maxPixel: 0)
                guard let self, let img, self.item?.key == key, i < self.pageLayers.count, self.state[i] == 2 else { return }
                self.pageLayers[i].contents = img
            }
        }
    }

    override func scrollWheel(with event: NSEvent) {
        if isZoomed { super.scrollWheel(with: event); return }
        if event.phase == [] && event.momentumPhase == [] {
            // 鼠标滚轮：左右连续时竖着滚 = 横着走
            if !vertical {
                let d = abs(event.scrollingDeltaY) >= abs(event.scrollingDeltaX) ? event.scrollingDeltaY : event.scrollingDeltaX
                var o = contentView.bounds.origin
                o.x -= d * (event.hasPreciseScrollingDeltas ? 1 : 48)
                contentView.setBoundsOrigin(clamp(o))
                reflectScrolledClipView(contentView)
                return
            }
            super.scrollWheel(with: event)
            return
        }
        guard !vertical else { super.scrollWheel(with: event); return }
        // 左右连续：手指往下拉是关闭，整个手势交给外面；其余是系统滚动
        if event.phase.contains(.began) { forwarding = nil; accX = 0; accY = 0 }
        if event.momentumPhase != [] {
            if forwarding == true { viewer?.pageScroll(event); forwarding = nil }
            else { super.scrollWheel(with: event) }
            return
        }
        if forwarding == nil {
            accX += event.scrollingDeltaX; accY += event.scrollingDeltaY
            if hypot(accX, accY) > 5 {
                forwarding = abs(accY) > abs(accX) * 1.4
                if forwarding == true { viewer?.pageScroll(event, began: true); return }
            }
        } else if forwarding == true {
            viewer?.pageScroll(event)
            if event.phase.contains(.ended) || event.phase.contains(.cancelled) { forwarding = nil }
            return
        }
        super.scrollWheel(with: event)
    }

    override func mouseDown(with event: NSEvent) {
        tapDownLocation = convert(event.locationInWindow, from: nil)
        super.mouseDown(with: event)
    }

    override func mouseUp(with event: NSEvent) {
        if let down = tapDownLocation {
            let up = convert(event.locationInWindow, from: nil)
            tapDownLocation = nil
            if hypot(up.x - down.x, up.y - down.y) < 6 {
                if retryFailedPage(at: up) {
                    return
                }
                onCanvasTap?(up, bounds)
            }
        }
        super.mouseUp(with: event)
    }
}

import AppKit

/// 原生漫画全幅阅读器视图：
/// - 底层复用共享核心 `ReaderStrip`（连续纵向 / 连续横向 / 一页一屏，原生惯性滚动与捏合缩放）
/// - 支持键盘翻页（←/→/空格/PgUp/PgDn/↑/↓/Home/End）、缩放（+/-/0/工具栏）、书签（b）与 Esc 返回
/// - 优先读取本机离线连续前缀 `file://` 页图，未下载部分回落在线接口；离线时可完整阅读已下载前缀
/// - 阅读进度自动防抖落盘到本机并异步同步到箱庭服务端
@MainActor
final class MangaReaderView: NSView {
    private let libraryStore: MangaLibraryStore
    private let offlineStore: MangaOfflineStore
    private let api: any MangaAPIProviding

    var onClose: (() -> Void)?
    var onProgressUpdated: ((MangaBook) -> Void)?
    var onAuthRequired: (() -> Void)?

    private let strip = ReaderStrip()
    private let dimOverlay = PassthroughView()
    private let topCapsule = GlassCapsule(radius: 18)
    private let bottomCapsule = GlassCapsule(radius: 18)
    private let statusContainer = NSView()
    private let statusLabel = NSTextField(wrappingLabelWithString: "")
    private lazy var retryButton = CapsuleActionButton("重新加载", symbol: "arrow.clockwise", style: .primary, height: 32, fontSize: 13) { [weak self] in
        self?.retryCurrentChapter()
    }
    private let toastCapsule = GlassCapsule(radius: 14)
    private let toastLabel = NSTextField(labelWithString: "")

    private lazy var backBtn = BarButton("返回", symbol: "chevron.left") { [weak self] in self?.closeReader() }
    private let titleLabel = NSTextField(labelWithString: "")
    private let subtitleLabel = NSTextField(labelWithString: "")
    private lazy var tocBtn = BarButton("目录", symbol: "list.bullet") { [weak self] in self?.showChapterMenu() }
    private lazy var markBtn = BarButton("书签", symbol: "bookmark") { [weak self] in self?.toggleBookmark() }
    private lazy var zoomOutBtn = BarButton("缩小", symbol: "minus.magnifyingglass") { [weak self] in self?.stepZoom(factor: 1 / 1.25) }
    private lazy var zoomResetBtn = BarButton("100%") { [weak self] in self?.resetZoom() }
    private lazy var zoomInBtn = BarButton("放大", symbol: "plus.magnifyingglass") { [weak self] in self?.stepZoom(factor: 1.25) }
    private lazy var optionsBtn = BarButton("阅读选项", symbol: "slider.horizontal.3") { [weak self] in self?.showOptionsMenu() }

    private lazy var prevChapterBtn = BarButton("上一话", symbol: "chevron.left") { [weak self] in self?.switchChapter(delta: -1) }
    private let pageSlider = CapsuleProgressSlider(frame: .zero)
    private let pageCounterLabel = NSTextField(labelWithString: "0 / 0")
    private lazy var nextChapterBtn = BarButton("下一话", symbol: "chevron.right") { [weak self] in self?.switchChapter(delta: 1) }

    private var currentBook: MangaBook?
    private var series: [MangaChapter] = []
    private var currentChapter: MangaChapter?
    private var currentChapterIndex: Int = 0
    private var currentPage: Int = 0
    private var totalPages: Int = 0
    private var resolvedPages: MangaLibraryStore.ResolvedChapterPages?
    private var settings = MangaReaderSettings(layout: .verticalStrip, rtl: true, brightness: 1.0)

    private var chromeVisible = true
    private var loadTask: Task<Void, Never>?
    private var persistWorkItem: DispatchWorkItem?
    private var toastWorkItem: DispatchWorkItem?
    private var lastSavedKey: String = ""

    init(libraryStore: MangaLibraryStore, offlineStore: MangaOfflineStore, api: any MangaAPIProviding) {
        self.libraryStore = libraryStore
        self.offlineStore = offlineStore
        self.api = api
        super.init(frame: .zero)
        wantsLayer = true
        buildUI()
        applyTheme()
    }

    required init?(coder: NSCoder) { fatalError() }

    override var isFlipped: Bool { true }
    override var acceptsFirstResponder: Bool { true }

    private func buildUI() {
        strip.autoresizingMask = [.width, .height]
        strip.onPage = { [weak self] page in
            self?.handlePageChanged(page)
        }
        strip.onZoomChange = { [weak self] mag in
            self?.updateZoomLabel(mag)
        }
        strip.onCanvasTap = { [weak self] point, bounds in
            self?.handleCanvasTap(at: point, in: bounds)
        }
        addSubview(strip)

        dimOverlay.wantsLayer = true
        dimOverlay.autoresizingMask = [.width, .height]
        dimOverlay.layer?.backgroundColor = NSColor.black.cgColor
        dimOverlay.alphaValue = 0
        addSubview(dimOverlay)

        // 加载/错误提示层
        statusContainer.isHidden = true
        statusLabel.font = .systemFont(ofSize: 13.5, weight: .medium)
        statusLabel.alignment = .center
        statusLabel.maximumNumberOfLines = 4
        statusContainer.addSubview(statusLabel)
        statusContainer.addSubview(retryButton)
        addSubview(statusContainer)

        // 顶部毛玻璃胶囊
        titleLabel.font = .systemFont(ofSize: 13, weight: .semibold)
        titleLabel.lineBreakMode = .byTruncatingTail
        subtitleLabel.font = .systemFont(ofSize: 11.5, weight: .regular)
        subtitleLabel.lineBreakMode = .byTruncatingTail

        for v in [backBtn, titleLabel, subtitleLabel, tocBtn, markBtn, zoomOutBtn, zoomResetBtn, zoomInBtn, optionsBtn] as [NSView] {
            topCapsule.addSubview(v)
        }
        addSubview(topCapsule)

        // 底部毛玻璃胶囊
        pageSlider.onValueChanged = { [weak self] val in
            self?.sliderChanged(val)
        }
        pageCounterLabel.font = .monospacedDigitSystemFont(ofSize: 12, weight: .medium)
        pageCounterLabel.alignment = .center

        for v in [prevChapterBtn, pageSlider, pageCounterLabel, nextChapterBtn] as [NSView] {
            bottomCapsule.addSubview(v)
        }
        addSubview(bottomCapsule)

        // Toast 胶囊
        toastLabel.font = .systemFont(ofSize: 12.5, weight: .medium)
        toastLabel.alignment = .center
        toastCapsule.addSubview(toastLabel)
        toastCapsule.alphaValue = 0
        toastCapsule.isHidden = true
        addSubview(toastCapsule)
    }

    func applyTheme() {
        layer?.backgroundColor = GalleryTheme.viewerBackdrop.cgColor
        strip.applyTheme()
        topCapsule.applyTheme()
        bottomCapsule.applyTheme()
        toastCapsule.applyTheme()
        titleLabel.textColor = GalleryTheme.textPrimary
        subtitleLabel.textColor = GalleryTheme.textSecondary
        pageCounterLabel.textColor = GalleryTheme.textPrimary
        statusLabel.textColor = GalleryTheme.textSecondary
        toastLabel.textColor = GalleryTheme.textPrimary
        retryButton.needsDisplay = true
        pageSlider.needsDisplay = true
        for b in [backBtn, tocBtn, markBtn, zoomOutBtn, zoomResetBtn, zoomInBtn, optionsBtn, prevChapterBtn, nextChapterBtn] {
            b.needsDisplay = true
        }
    }

    override func layout() {
        super.layout()
        let w = bounds.width
        let h = bounds.height
        strip.frame = bounds
        dimOverlay.frame = bounds

        // 状态层居中
        let boxW = min(420, max(240, w - 64))
        statusContainer.frame = NSRect(x: (w - boxW) / 2, y: (h - 110) / 2, width: boxW, height: 110)
        statusLabel.frame = NSRect(x: 0, y: 12, width: boxW, height: 48)
        let btnW = max(108, retryButton.fittingWidth)
        retryButton.frame = NSRect(x: (boxW - btnW) / 2, y: 66, width: btnW, height: 32)

        // 顶部浮层胶囊（避开顶部窗口拖拽区）
        let padX: CGFloat = 18
        let topW = min(920, max(360, w - padX * 2))
        let topH: CGFloat = 44
        let topY: CGFloat = chromeVisible ? 34 : -topH - 12
        topCapsule.frame = NSRect(x: (w - topW) / 2, y: topY, width: topW, height: topH)
        layoutTopCapsule()

        // 底部浮层胶囊
        let botW = min(640, max(320, w - padX * 2))
        let botH: CGFloat = 42
        let botY: CGFloat = chromeVisible ? (h - botH - 18) : (h + 12)
        bottomCapsule.frame = NSRect(x: (w - botW) / 2, y: botY, width: botW, height: botH)
        layoutBottomCapsule()

        // Toast
        toastLabel.sizeToFit()
        let tw = min(w - 60, toastLabel.frame.width + 28)
        let th: CGFloat = 30
        toastCapsule.frame = NSRect(x: (w - tw) / 2, y: 88, width: tw, height: th)
        toastLabel.frame = NSRect(x: 14, y: (th - toastLabel.frame.height) / 2, width: tw - 28, height: toastLabel.frame.height)
    }

    private func layoutTopCapsule() {
        let w = topCapsule.bounds.width
        let h = topCapsule.bounds.height
        let btnY = (h - BarButton.height) / 2
        var lx: CGFloat = 8
        backBtn.frame = NSRect(x: lx, y: btnY, width: 32, height: BarButton.height)
        lx += 36

        var rx = w - 8
        let rightButtons: [BarButton] = [optionsBtn, zoomInBtn, zoomResetBtn, zoomOutBtn, markBtn, tocBtn]
        for btn in rightButtons {
            let bw = btn.fittingWidth
            rx -= bw
            btn.frame = NSRect(x: rx, y: btnY, width: bw, height: BarButton.height)
            rx -= 4
        }

        let titleW = max(80, rx - lx - 8)
        titleLabel.frame = NSRect(x: lx, y: 6, width: titleW, height: 17)
        subtitleLabel.frame = NSRect(x: lx, y: 23, width: titleW, height: 15)
    }

    private func layoutBottomCapsule() {
        let w = bottomCapsule.bounds.width
        let h = bottomCapsule.bounds.height
        let btnY = (h - BarButton.height) / 2
        let prevW = prevChapterBtn.fittingWidth
        let nextW = nextChapterBtn.fittingWidth
        prevChapterBtn.frame = NSRect(x: 8, y: btnY, width: prevW, height: BarButton.height)
        nextChapterBtn.frame = NSRect(x: w - nextW - 8, y: btnY, width: nextW, height: BarButton.height)

        let counterW: CGFloat = 78
        let counterX = nextChapterBtn.frame.minX - counterW - 6
        pageCounterLabel.frame = NSRect(x: counterX, y: (h - 18) / 2, width: counterW, height: 18)

        let sliderX = prevChapterBtn.frame.maxX + 10
        let sliderW = max(60, counterX - sliderX - 10)
        pageSlider.frame = NSRect(x: sliderX, y: (h - 22) / 2, width: sliderW, height: 22)
    }

    // MARK: - 打开与章节加载

    func open(book: MangaBook, series: [MangaChapter], chapter: MangaChapter, page: Int) {
        persistProgressNow()
        currentBook = libraryStore.book(id: book.id) ?? book
        self.series = series.isEmpty ? [chapter] : series
        settings = MangaReaderSettings.load(book: book.summary)
        applyBrightness()
        setChromeVisible(true, animated: false)
        loadChapter(chapter, initialPage: page)
        window?.makeFirstResponder(self)
    }

    func closeReader() {
        persistProgressNow()
        loadTask?.cancel()
        loadTask = nil
        strip.clear()
        onClose?()
    }

    private func loadChapter(_ chapter: MangaChapter, initialPage: Int) {
        persistProgressNow()
        loadTask?.cancel()
        currentChapter = chapter
        currentChapterIndex = series.firstIndex(where: { $0.id == chapter.id }) ?? 0
        totalPages = 0
        currentPage = max(0, initialPage)
        resolvedPages = nil
        lastSavedKey = ""
        strip.clear()

        let unit = MangaChapterGroup.classify(chapter).unit
        prevChapterBtn.toolTip = "上一\(unit)"
        nextChapterBtn.toolTip = "下一\(unit)"
        titleLabel.stringValue = currentBook?.title ?? "漫画"
        subtitleLabel.stringValue = "\(chapter.title) · 加载中…"
        pageCounterLabel.stringValue = "— / —"
        pageSlider.isEnabled = false
        showStatus("正在加载「\(chapter.title)」…", showRetry: false)
        updateChapterNavButtons()

        guard let book = currentBook else { return }
        let bookID = book.id
        let chapterID = chapter.id

        loadTask = Task { @MainActor [weak self] in
            guard let self else { return }
            let offlineEntry = self.offlineStore.entry(bookID: bookID, chapterID: chapterID)
            var onlineCount: Int?
            var fetchError: GalleryError?

            if let offlineEntry, offlineEntry.isComplete {
                onlineCount = nil
            } else {
                do {
                    onlineCount = try await self.api.fetchPageCount(bookID: bookID, chapterID: chapterID)
                } catch is CancellationError {
                    return
                } catch let err as GalleryError {
                    fetchError = err
                } catch {
                    fetchError = GalleryError(message: "暂时无法打开这一话", status: 0)
                }
            }

            guard !Task.isCancelled else { return }

            if let resolved = self.libraryStore.resolveChapterPages(bookID: bookID, chapterID: chapterID, onlineCount: onlineCount) {
                self.resolvedPages = resolved
                self.totalPages = resolved.totalCount
                self.currentPage = min(max(0, initialPage), max(0, resolved.totalCount - 1))
                self.hideStatus()
                self.renderStrip(at: self.currentPage)
                self.updateHeaderAndDock()
                self.schedulePersistProgress()
                if resolved.isOfflineOnly && !resolved.isFullyOffline {
                    self.showToast("离线模式 · 可阅读已下载的前 \(resolved.offlinePrefixCount) 页")
                } else if resolved.isFullyOffline {
                    self.showToast("正在读取本机离线章节")
                }
            } else {
                if let fetchError, fetchError.status == 401 || fetchError.status == 403 {
                    self.showStatus("尚未登录箱庭，无法读取在线章节。\n请先登录，或打开已下载的离线章节。", showRetry: true)
                    self.onAuthRequired?()
                } else {
                    self.showStatus(fetchError?.message ?? "这一话暂时打不开", showRetry: true)
                }
                self.setChromeVisible(true, animated: true)
            }
        }
    }

    private func renderStrip(at page: Int) {
        guard let book = currentBook, let chapter = currentChapter, let resolved = resolvedPages else { return }
        let key = "\(book.id)/\(chapter.id)#\(settings.layout.rawValue)"
        let item = GalleryItem(mangaChapterKey: key, title: chapter.title, pageURLs: resolved.pageURLs)
        let prefs = settings.layout.makeReaderPrefs()
        let backingScale = window?.backingScaleFactor ?? 2
        strip.show(item, prefs: prefs, page: page, scale: backingScale, rtlHorizontal: settings.rtl)
        updateZoomLabel(strip.magnification)
    }

    private func updateHeaderAndDock() {
        guard let book = currentBook, let chapter = currentChapter else { return }
        titleLabel.stringValue = book.title
        var sub = chapter.title
        if let resolved = resolvedPages {
            if resolved.isFullyOffline {
                sub += " · 本机离线"
            } else if resolved.isOfflineOnly {
                sub += " · 仅离线前 \(resolved.offlinePrefixCount) 页"
            } else if resolved.offlinePrefixCount > 0 {
                sub += " · 已缓存前 \(resolved.offlinePrefixCount) 页"
            }
        }
        subtitleLabel.stringValue = sub

        if totalPages > 0 {
            pageCounterLabel.stringValue = "\(currentPage + 1) / \(totalPages)"
            pageSlider.minValue = 0
            pageSlider.maxValue = Double(max(0, totalPages - 1))
            pageSlider.doubleValue = Double(currentPage)
            pageSlider.isEnabled = totalPages > 1
        } else {
            pageCounterLabel.stringValue = "0 / 0"
            pageSlider.isEnabled = false
        }

        let marked = (libraryStore.book(id: book.id) ?? book).hasMark(chapterID: chapter.id, page: currentPage)
        markBtn.symbol = marked ? "bookmark.fill" : "bookmark"
        markBtn.tint = marked ? GalleryTheme.rose : nil
        markBtn.isOn = marked
        markBtn.toolTip = marked ? "移除书签（B）" : "添加书签（B）"
        markBtn.needsDisplay = true

        updateChapterNavButtons()
    }

    private func updateChapterNavButtons() {
        let hasPrev = currentChapterIndex > 0 && !series[currentChapterIndex - 1].locked
        let hasNext = (currentChapterIndex + 1) < series.count && !series[currentChapterIndex + 1].locked
        prevChapterBtn.alphaValue = hasPrev ? 1 : 0.35
        nextChapterBtn.alphaValue = hasNext ? 1 : 0.35
    }

    private func updateZoomLabel(_ mag: CGFloat) {
        let pct = Int(round(mag * 100))
        zoomResetBtn.title = "\(pct)%"
        zoomResetBtn.needsDisplay = true
        needsLayout = true
    }

    // MARK: - 进度持久化

    private func handlePageChanged(_ page: Int) {
        guard totalPages > 0 else { return }
        currentPage = min(max(0, page), totalPages - 1)
        updateHeaderAndDock()
        schedulePersistProgress()
    }

    private func schedulePersistProgress() {
        persistWorkItem?.cancel()
        let item = DispatchWorkItem { [weak self] in
            self?.persistProgressNow()
        }
        persistWorkItem = item
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.35, execute: item)
    }

    func persistProgressNow() {
        persistWorkItem?.cancel()
        persistWorkItem = nil
        guard let book = currentBook, let chapter = currentChapter, totalPages > 0 else { return }
        let saveKey = "\(book.id)/\(chapter.id)/\(currentPage)/\(totalPages)"
        guard saveKey != lastSavedKey else { return }
        lastSavedKey = saveKey
        let updated = libraryStore.recordReadProgress(
            book: book,
            chapter: chapter,
            page: currentPage,
            count: totalPages
        )
        currentBook = updated
        onProgressUpdated?(updated)
    }

    // MARK: - 翻页、缩放与交互

    private func stepPage(delta: Int) {
        guard totalPages > 0 else { return }
        if !strip.step(delta) {
            switchChapter(delta: delta > 0 ? 1 : -1)
        }
    }

    private func stepReading(delta: Int) {
        guard totalPages > 0 else { return }
        if settings.layout == .verticalStrip {
            strip.scrollByScreen(delta)
        } else {
            stepPage(delta: delta)
        }
    }

    private func switchChapter(delta: Int) {
        let nextIdx = currentChapterIndex + delta
        guard nextIdx >= 0, nextIdx < series.count else {
            showToast(delta < 0 ? "已经是第一章了" : "已读到最后一章")
            setChromeVisible(true, animated: true)
            return
        }
        let target = series[nextIdx]
        if target.locked {
            showToast("该章节暂未开放")
            return
        }
        let targetPage = delta > 0 ? 0 : (currentBook.map { libraryStore.resumePage(for: $0, chapterID: target.id) } ?? 0)
        loadChapter(target, initialPage: targetPage)
    }

    private func stepZoom(factor: CGFloat) {
        strip.zoomBy(factor: factor, animated: true)
    }

    private func resetZoom() {
        strip.resetZoom(animated: true)
    }

    private func toggleBookmark() {
        guard let book = currentBook, let chapter = currentChapter, totalPages > 0 else { return }
        let result = libraryStore.toggleMark(book: book, chapter: chapter, page: currentPage, count: totalPages)
        currentBook = result.book
        updateHeaderAndDock()
        onProgressUpdated?(result.book)
        showToast(result.enabled ? "已标记第 \(currentPage + 1) 页" : "已移除书签")
    }

    private func handleCanvasTap(at point: NSPoint, in rect: NSRect) {
        guard rect.width > 0 else { return }
        if strip.isZoomed {
            setChromeVisible(!chromeVisible, animated: true)
            return
        }
        let ratio = point.x / rect.width
        if ratio < 0.25 {
            stepPage(delta: settings.rtl ? 1 : -1)
        } else if ratio > 0.75 {
            stepPage(delta: settings.rtl ? -1 : 1)
        } else {
            setChromeVisible(!chromeVisible, animated: true)
        }
    }

    private func setChromeVisible(_ visible: Bool, animated: Bool) {
        chromeVisible = visible
        if animated {
            needsLayout = true
            NSAnimationContext.runAnimationGroup { ctx in
                ctx.duration = GalleryMotion.quick
                ctx.timingFunction = GalleryMotion.ease
                self.animator().layoutSubtreeIfNeeded()
                self.topCapsule.animator().alphaValue = visible ? 1 : 0
                self.bottomCapsule.animator().alphaValue = visible ? 1 : 0
            }
        } else {
            topCapsule.alphaValue = visible ? 1 : 0
            bottomCapsule.alphaValue = visible ? 1 : 0
            needsLayout = true
        }
    }

    private func applyBrightness() {
        let clamped = min(1.0, max(0.45, settings.brightness))
        dimOverlay.alphaValue = CGFloat(1.0 - clamped)
    }

    private func showChapterMenu() {
        let menu = NSMenu(title: "章节目录")
        for c in series {
            let item = menu.add(c.shortTitle, checked: c.id == currentChapter?.id) { [weak self] in
                guard let self, c.id != self.currentChapter?.id else { return }
                let page = self.currentBook.map { self.libraryStore.resumePage(for: $0, chapterID: c.id) } ?? 0
                self.loadChapter(c, initialPage: page)
            }
            item.isEnabled = !c.locked
        }
        menu.popUp(positioning: nil, at: NSPoint(x: 0, y: tocBtn.bounds.height + 6), in: tocBtn)
    }

    private func showOptionsMenu() {
        guard let book = currentBook else { return }
        let menu = NSMenu(title: "阅读选项")
        menu.addNote("阅读版式")
        for layout in MangaReaderLayout.allCases {
            menu.add(layout.displayName, checked: settings.layout == layout) { [weak self] in
                guard let self else { return }
                self.settings.layout = layout
                self.settings.save(bookID: book.id)
                self.renderStrip(at: self.currentPage)
            }
        }
        menu.addItem(.separator())
        menu.addNote("键盘与点按方向")
        menu.add("从右向左（日漫）", checked: settings.rtl) { [weak self] in
            guard let self else { return }
            self.settings.rtl = true
            self.settings.save(bookID: book.id)
        }
        menu.add("从左向右", checked: !settings.rtl) { [weak self] in
            guard let self else { return }
            self.settings.rtl = false
            self.settings.save(bookID: book.id)
        }
        menu.addItem(.separator())
        menu.addNote("护眼亮度")
        for (label, value) in [("100%（默认）", 1.0), ("85%", 0.85), ("70%", 0.70), ("55%（夜间）", 0.55)] {
            menu.add(label, checked: abs(settings.brightness - value) < 0.03) { [weak self] in
                guard let self else { return }
                self.settings.brightness = value
                self.settings.save(bookID: book.id)
                self.applyBrightness()
            }
        }
        menu.popUp(positioning: nil, at: NSPoint(x: 0, y: optionsBtn.bounds.height + 6), in: optionsBtn)
    }

    private func sliderChanged(_ value: Double) {
        guard totalPages > 0 else { return }
        let target = min(totalPages - 1, max(0, Int(round(value))))
        if target != currentPage {
            strip.scrollToPage(target, animated: false)
            handlePageChanged(target)
        }
    }

    private func retryCurrentChapter() {
        guard let chapter = currentChapter else { return }
        loadChapter(chapter, initialPage: currentPage)
    }

    private func showStatus(_ text: String, showRetry: Bool) {
        statusLabel.stringValue = text
        retryButton.isHidden = !showRetry
        statusContainer.isHidden = false
        needsLayout = true
    }

    private func hideStatus() {
        statusContainer.isHidden = true
    }

    private func showToast(_ text: String) {
        toastWorkItem?.cancel()
        toastLabel.stringValue = text
        toastCapsule.isHidden = false
        needsLayout = true
        NSAnimationContext.runAnimationGroup { ctx in
            ctx.duration = GalleryMotion.quick
            toastCapsule.animator().alphaValue = 1
        }
        let work = DispatchWorkItem { [weak self] in
            guard let self else { return }
            NSAnimationContext.runAnimationGroup({ ctx in
                ctx.duration = GalleryMotion.move
                self.toastCapsule.animator().alphaValue = 0
            }, completionHandler: { [weak self] in
                self?.toastCapsule.isHidden = true
            })
        }
        toastWorkItem = work
        DispatchQueue.main.asyncAfter(deadline: .now() + 2.2, execute: work)
    }

    // MARK: - 键盘快捷键（←→ / 空格 / PgUp / PgDn / 缩放 / 书签 / Esc）

    override func keyDown(with event: NSEvent) {
        let mods = event.modifierFlags.intersection(.deviceIndependentFlagsMask)
        if mods.contains(.command) || mods.contains(.control) || mods.contains(.option) {
            super.keyDown(with: event)
            return
        }

        switch event.keyCode {
        case 53: // Escape
            if strip.isZoomed {
                resetZoom()
            } else {
                closeReader()
            }
            return
        case 123: // Left Arrow
            stepPage(delta: settings.rtl ? 1 : -1)
            return
        case 124: // Right Arrow
            stepPage(delta: settings.rtl ? -1 : 1)
            return
        case 49: // Space
            stepReading(delta: mods.contains(.shift) ? -1 : 1)
            return
        case 116: // PageUp
            stepReading(delta: -1)
            return
        case 121: // PageDown
            stepReading(delta: 1)
            return
        case 126: // Up Arrow
            stepReading(delta: -1)
            return
        case 125: // Down Arrow
            stepReading(delta: 1)
            return
        case 115: // Home
            if totalPages > 0 { strip.scrollToPage(0, animated: false); handlePageChanged(0) }
            return
        case 119: // End
            if totalPages > 0 { strip.scrollToPage(totalPages - 1, animated: false); handlePageChanged(totalPages - 1) }
            return
        default:
            break
        }

        switch event.charactersIgnoringModifiers?.lowercased() {
        case "+", "=":
            stepZoom(factor: 1.25)
        case "-":
            stepZoom(factor: 1 / 1.25)
        case "0":
            resetZoom()
        case "b":
            toggleBookmark()
        case "t":
            showChapterMenu()
        default:
            super.keyDown(with: event)
        }
    }
}

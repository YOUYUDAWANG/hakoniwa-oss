import AppKit

/// 极简毛玻璃胶囊搜索栏（替代灰塑料框 NSSearchField）。
private final class MangaSearchCapsule: NSView, NSTextFieldDelegate {
    private let capsule = GlassCapsule(radius: 17)
    private let iconView = NSImageView()
    private let field = NSTextField()
    private lazy var clearBtn = BarButton("清空", symbol: "xmark.circle.fill") { [weak self] in
        self?.clearText()
    }

    var onChange: ((String) -> Void)?
    var onSubmit: ((String) -> Void)?

    var stringValue: String {
        get { field.stringValue }
        set {
            field.stringValue = newValue
            clearBtn.isHidden = newValue.isEmpty
            needsLayout = true
        }
    }

    var placeholderString: String = "搜索书架或漫画" {
        didSet { applyTheme() }
    }

    override init(frame frameRect: NSRect) {
        super.init(frame: frameRect)
        wantsLayer = true
        addSubview(capsule)

        iconView.imageScaling = .scaleProportionallyDown
        capsule.addSubview(iconView)

        field.isBordered = false
        field.drawsBackground = false
        field.focusRingType = .none
        field.font = .systemFont(ofSize: 13, weight: .regular)
        field.delegate = self
        field.cell?.usesSingleLineMode = true
        field.cell?.isScrollable = true
        capsule.addSubview(field)

        clearBtn.isHidden = true
        capsule.addSubview(clearBtn)
        applyTheme()
    }

    required init?(coder: NSCoder) { fatalError() }
    override var isFlipped: Bool { true }

    func focus() {
        window?.makeFirstResponder(field)
    }

    private func clearText() {
        field.stringValue = ""
        clearBtn.isHidden = true
        needsLayout = true
        onChange?("")
        onSubmit?("")
    }

    func applyTheme() {
        capsule.applyTheme()
        iconView.image = NSImage(systemSymbolName: "magnifyingglass", accessibilityDescription: "搜索")?
            .withSymbolConfiguration(.init(pointSize: 12.5, weight: .medium).applying(.init(paletteColors: [GalleryTheme.textMuted])))
        field.textColor = GalleryTheme.textPrimary
        field.appearance = GalleryTheme.appearance
        field.placeholderAttributedString = NSAttributedString(
            string: placeholderString,
            attributes: [.font: NSFont.systemFont(ofSize: 13, weight: .regular), .foregroundColor: GalleryTheme.textMuted]
        )
        clearBtn.tint = GalleryTheme.textMuted
        clearBtn.needsDisplay = true
    }

    override func layout() {
        super.layout()
        capsule.frame = bounds
        let h = bounds.height
        iconView.frame = NSRect(x: 11, y: (h - 16) / 2, width: 16, height: 16)
        clearBtn.isHidden = field.stringValue.isEmpty
        clearBtn.frame = NSRect(x: bounds.width - 28, y: (h - 24) / 2, width: 24, height: 24)
        let rightPad: CGFloat = clearBtn.isHidden ? 10 : 30
        field.frame = NSRect(x: 32, y: (h - 19) / 2, width: max(40, bounds.width - 32 - rightPad), height: 19)
    }

    func controlTextDidChange(_ obj: Notification) {
        clearBtn.isHidden = field.stringValue.isEmpty
        needsLayout = true
        onChange?(field.stringValue)
    }

    func control(_ control: NSControl, textView: NSTextView, doCommandBy commandSelector: Selector) -> Bool {
        if commandSelector == #selector(NSResponder.insertNewline(_:)) {
            onSubmit?(field.stringValue)
            return true
        }
        return false
    }
}

/// 书架封面格子视图（内容为主角：3:4 封面海报圆角图 + 精简标题、进度与单色离线角标）
@objc(HKMangaCoverItem)
private final class MangaCoverCollectionItem: NSCollectionViewItem {
    static let reuseID = NSUserInterfaceItemIdentifier("MangaCoverItem")

    private final class HoverHost: NSView {
        var onHover: ((Bool) -> Void)?
        override func updateTrackingAreas() {
            super.updateTrackingAreas()
            trackingAreas.forEach(removeTrackingArea)
            addTrackingArea(NSTrackingArea(rect: bounds, options: [.mouseEnteredAndExited, .activeInKeyWindow], owner: self))
        }
        override func mouseEntered(with event: NSEvent) { onHover?(true) }
        override func mouseExited(with event: NSEvent) { onHover?(false) }
    }

    private let coverHost = HoverHost()
    private let coverImageView = NSImageView()
    private let fallbackTitle = NSTextField(wrappingLabelWithString: "")
    private let badgeContainer = NSView()
    private let badgeLabel = NSTextField(labelWithString: "")
    private let pinBadge = NSImageView()
    private let titleLabel = NSTextField(labelWithString: "")
    private let subtitleLabel = NSTextField(labelWithString: "")

    private var imageTask: Task<Void, Never>?
    private var clickAction: (() -> Void)?

    override func loadView() {
        let root = NSView(frame: NSRect(x: 0, y: 0, width: 156, height: 256))
        root.wantsLayer = true
        view = root

        coverHost.wantsLayer = true
        coverHost.layer?.cornerRadius = GalleryTheme.tileRadius
        coverHost.layer?.cornerCurve = .continuous
        coverHost.layer?.masksToBounds = true
        coverHost.translatesAutoresizingMaskIntoConstraints = false
        coverHost.onHover = { [weak self] hovering in
            guard let self else { return }
            NSAnimationContext.runAnimationGroup { ctx in
                ctx.duration = GalleryMotion.quick
                self.coverHost.layer?.borderWidth = hovering ? 1 : 0
                self.coverHost.layer?.borderColor = GalleryTheme.selectedRing.withAlphaComponent(0.35).cgColor
            }
        }

        coverImageView.imageScaling = .scaleProportionallyUpOrDown
        coverImageView.imageAlignment = .alignCenter
        coverImageView.translatesAutoresizingMaskIntoConstraints = false

        fallbackTitle.font = .systemFont(ofSize: 12, weight: .medium)
        fallbackTitle.alignment = .center
        fallbackTitle.maximumNumberOfLines = 3
        fallbackTitle.translatesAutoresizingMaskIntoConstraints = false

        badgeContainer.wantsLayer = true
        badgeContainer.layer?.cornerRadius = 9
        badgeContainer.layer?.cornerCurve = .continuous
        badgeContainer.layer?.borderWidth = 0.5
        badgeContainer.layer?.borderColor = NSColor.white.withAlphaComponent(0.14).cgColor
        badgeContainer.translatesAutoresizingMaskIntoConstraints = false

        badgeLabel.font = .monospacedDigitSystemFont(ofSize: 10, weight: .semibold)
        badgeLabel.translatesAutoresizingMaskIntoConstraints = false
        badgeContainer.addSubview(badgeLabel)

        pinBadge.imageScaling = .scaleProportionallyDown
        pinBadge.isHidden = true
        pinBadge.translatesAutoresizingMaskIntoConstraints = false

        coverHost.addSubview(fallbackTitle)
        coverHost.addSubview(coverImageView)
        coverHost.addSubview(badgeContainer)
        coverHost.addSubview(pinBadge)

        titleLabel.font = .systemFont(ofSize: 13, weight: .semibold)
        titleLabel.lineBreakMode = .byTruncatingTail
        titleLabel.maximumNumberOfLines = 1
        titleLabel.translatesAutoresizingMaskIntoConstraints = false

        subtitleLabel.font = .systemFont(ofSize: 11.5, weight: .regular)
        subtitleLabel.lineBreakMode = .byTruncatingTail
        subtitleLabel.maximumNumberOfLines = 1
        subtitleLabel.translatesAutoresizingMaskIntoConstraints = false

        root.addSubview(coverHost)
        root.addSubview(titleLabel)
        root.addSubview(subtitleLabel)

        NSLayoutConstraint.activate([
            coverHost.topAnchor.constraint(equalTo: root.topAnchor),
            coverHost.leadingAnchor.constraint(equalTo: root.leadingAnchor),
            coverHost.trailingAnchor.constraint(equalTo: root.trailingAnchor),
            coverHost.heightAnchor.constraint(equalTo: coverHost.widthAnchor, multiplier: 4.0 / 3.0),

            coverImageView.topAnchor.constraint(equalTo: coverHost.topAnchor),
            coverImageView.bottomAnchor.constraint(equalTo: coverHost.bottomAnchor),
            coverImageView.leadingAnchor.constraint(equalTo: coverHost.leadingAnchor),
            coverImageView.trailingAnchor.constraint(equalTo: coverHost.trailingAnchor),

            fallbackTitle.centerYAnchor.constraint(equalTo: coverHost.centerYAnchor),
            fallbackTitle.leadingAnchor.constraint(equalTo: coverHost.leadingAnchor, constant: 10),
            fallbackTitle.trailingAnchor.constraint(equalTo: coverHost.trailingAnchor, constant: -10),

            badgeContainer.topAnchor.constraint(equalTo: coverHost.topAnchor, constant: 8),
            badgeContainer.trailingAnchor.constraint(equalTo: coverHost.trailingAnchor, constant: -8),

            badgeLabel.topAnchor.constraint(equalTo: badgeContainer.topAnchor, constant: 2.5),
            badgeLabel.bottomAnchor.constraint(equalTo: badgeContainer.bottomAnchor, constant: -2.5),
            badgeLabel.leadingAnchor.constraint(equalTo: badgeContainer.leadingAnchor, constant: 7),
            badgeLabel.trailingAnchor.constraint(equalTo: badgeContainer.trailingAnchor, constant: -7),

            pinBadge.bottomAnchor.constraint(equalTo: coverHost.bottomAnchor, constant: -8),
            pinBadge.trailingAnchor.constraint(equalTo: coverHost.trailingAnchor, constant: -8),
            pinBadge.widthAnchor.constraint(equalToConstant: 18),
            pinBadge.heightAnchor.constraint(equalToConstant: 18),

            titleLabel.topAnchor.constraint(equalTo: coverHost.bottomAnchor, constant: 7),
            titleLabel.leadingAnchor.constraint(equalTo: root.leadingAnchor, constant: 2),
            titleLabel.trailingAnchor.constraint(equalTo: root.trailingAnchor, constant: -2),

            subtitleLabel.topAnchor.constraint(equalTo: titleLabel.bottomAnchor, constant: 2),
            subtitleLabel.leadingAnchor.constraint(equalTo: root.leadingAnchor, constant: 2),
            subtitleLabel.trailingAnchor.constraint(equalTo: root.trailingAnchor, constant: -2),
        ])

        let click = NSClickGestureRecognizer(target: self, action: #selector(handleClick))
        root.addGestureRecognizer(click)
    }

    func configure(
        book: MangaBook,
        coverPath: String,
        offlineBadge: String?,
        isDownloading: Bool,
        onOpen: @escaping () -> Void
    ) {
        clickAction = onOpen
        titleLabel.stringValue = book.title
        fallbackTitle.stringValue = book.title
        if let pos = book.progress {
            subtitleLabel.stringValue = pos.displayText
        } else {
            subtitleLabel.stringValue = book.sourceLabel
        }

        pinBadge.isHidden = !book.pinned
        if book.pinned {
            pinBadge.image = NSImage(systemSymbolName: "heart.fill", accessibilityDescription: "已收藏")?
                .withSymbolConfiguration(.init(pointSize: 11, weight: .semibold).applying(.init(paletteColors: [GalleryTheme.rose])))
        }

        if let offlineBadge, !offlineBadge.isEmpty {
            badgeLabel.stringValue = offlineBadge
            badgeContainer.isHidden = false
            // 严守单强调色纪律：暖黑/暖白高对比，不用琥珀色
            if isDownloading {
                badgeContainer.layer?.backgroundColor = NSColor(srgbRed: 0.953, green: 0.941, blue: 0.918, alpha: 0.92).cgColor
                badgeLabel.textColor = GalleryTheme.darkInk
            } else {
                badgeContainer.layer?.backgroundColor = NSColor(srgbRed: 0.067, green: 0.067, blue: 0.063, alpha: 0.62).cgColor
                badgeLabel.textColor = .white
            }
        } else {
            badgeContainer.isHidden = true
        }

        applyTheme()
        loadCover(path: coverPath, bookID: book.id)
    }

    func applyTheme() {
        coverHost.layer?.backgroundColor = GalleryTheme.tilePlaceholder.cgColor
        fallbackTitle.textColor = GalleryTheme.textMuted
        titleLabel.textColor = GalleryTheme.textPrimary
        subtitleLabel.textColor = GalleryTheme.textSecondary
    }

    private func loadCover(path: String, bookID: Int) {
        imageTask?.cancel()
        coverImageView.image = nil
        fallbackTitle.isHidden = false
        let cacheID = "manga:cover:\(bookID)"
        if let cached = GalleryImages.shared.anyCached(cacheID) {
            coverImageView.image = NSImage(cgImage: cached, size: NSSize(width: cached.width, height: cached.height))
            fallbackTitle.isHidden = true
            return
        }
        imageTask = Task { @MainActor [weak self] in
            let cg = await GalleryImages.shared.load(path, cacheID: cacheID, maxPixel: 480)
            guard let self, let cg, !Task.isCancelled else { return }
            self.coverImageView.image = NSImage(cgImage: cg, size: NSSize(width: cg.width, height: cg.height))
            self.fallbackTitle.isHidden = true
        }
    }

    override func prepareForReuse() {
        super.prepareForReuse()
        imageTask?.cancel()
        imageTask = nil
        coverImageView.image = nil
        clickAction = nil
    }

    @objc private func handleClick() {
        clickAction?()
    }
}

/// 作品详情页单行章节：点击整行直接阅读（带悬停态），右侧只留精简单色胶囊下载/删除动作。
private final class MangaChapterRowView: NSView {
    private let currentDot = NSView()
    private let titleLabel = NSTextField(labelWithString: "")
    private let metaLabel = NSTextField(labelWithString: "")
    private lazy var downloadButton = CapsuleActionButton("下载", symbol: "arrow.down.circle", style: .secondary, height: 26, fontSize: 12) { [weak self] in
        self?.onToggleDownload?()
    }
    private lazy var deleteButton = CapsuleActionButton("", symbol: "trash", style: .ghost, height: 26, fontSize: 12) { [weak self] in
        self?.onDelete?()
    }
    private let divider = NSView()

    private var locked = false
    private var hovering = false
    private var onRead: (() -> Void)?
    private var onToggleDownload: (() -> Void)?
    private var onDelete: (() -> Void)?

    override init(frame frameRect: NSRect) {
        super.init(frame: frameRect)
        wantsLayer = true
        layer?.cornerRadius = 8
        layer?.cornerCurve = .continuous
        translatesAutoresizingMaskIntoConstraints = false

        currentDot.wantsLayer = true
        currentDot.layer?.cornerRadius = 3
        currentDot.isHidden = true
        currentDot.translatesAutoresizingMaskIntoConstraints = false

        titleLabel.font = .systemFont(ofSize: 13.5, weight: .medium)
        titleLabel.lineBreakMode = .byTruncatingTail
        titleLabel.translatesAutoresizingMaskIntoConstraints = false

        metaLabel.font = .monospacedDigitSystemFont(ofSize: 11.5, weight: .regular)
        metaLabel.lineBreakMode = .byTruncatingTail
        metaLabel.translatesAutoresizingMaskIntoConstraints = false

        downloadButton.horizontalPadding = 11
        downloadButton.translatesAutoresizingMaskIntoConstraints = false
        deleteButton.horizontalPadding = 8
        deleteButton.translatesAutoresizingMaskIntoConstraints = false

        divider.wantsLayer = true
        divider.translatesAutoresizingMaskIntoConstraints = false

        addSubview(currentDot)
        addSubview(titleLabel)
        addSubview(metaLabel)
        addSubview(downloadButton)
        addSubview(deleteButton)
        addSubview(divider)

        NSLayoutConstraint.activate([
            heightAnchor.constraint(equalToConstant: 52),

            currentDot.leadingAnchor.constraint(equalTo: leadingAnchor, constant: 8),
            currentDot.centerYAnchor.constraint(equalTo: titleLabel.centerYAnchor),
            currentDot.widthAnchor.constraint(equalToConstant: 6),
            currentDot.heightAnchor.constraint(equalToConstant: 6),

            titleLabel.leadingAnchor.constraint(equalTo: leadingAnchor, constant: 20),
            titleLabel.topAnchor.constraint(equalTo: topAnchor, constant: 8),
            titleLabel.trailingAnchor.constraint(lessThanOrEqualTo: downloadButton.leadingAnchor, constant: -12),

            metaLabel.leadingAnchor.constraint(equalTo: titleLabel.leadingAnchor),
            metaLabel.topAnchor.constraint(equalTo: titleLabel.bottomAnchor, constant: 2),
            metaLabel.trailingAnchor.constraint(lessThanOrEqualTo: downloadButton.leadingAnchor, constant: -12),

            deleteButton.trailingAnchor.constraint(equalTo: trailingAnchor, constant: -6),
            deleteButton.centerYAnchor.constraint(equalTo: centerYAnchor),

            downloadButton.trailingAnchor.constraint(equalTo: deleteButton.leadingAnchor, constant: -4),
            downloadButton.centerYAnchor.constraint(equalTo: centerYAnchor),

            divider.leadingAnchor.constraint(equalTo: leadingAnchor, constant: 8),
            divider.trailingAnchor.constraint(equalTo: trailingAnchor, constant: -8),
            divider.bottomAnchor.constraint(equalTo: bottomAnchor),
            divider.heightAnchor.constraint(equalToConstant: 0.5),
        ])
    }

    required init?(coder: NSCoder) { fatalError() }

    override func updateTrackingAreas() {
        super.updateTrackingAreas()
        trackingAreas.forEach(removeTrackingArea)
        addTrackingArea(NSTrackingArea(rect: bounds, options: [.mouseEnteredAndExited, .activeInKeyWindow], owner: self))
    }

    override func mouseEntered(with event: NSEvent) {
        guard !locked else { return }
        hovering = true
        layer?.backgroundColor = GalleryTheme.pillHoverFill.cgColor
    }

    override func mouseExited(with event: NSEvent) {
        hovering = false
        layer?.backgroundColor = NSColor.clear.cgColor
    }

    override func mouseUp(with event: NSEvent) {
        guard !locked else { return }
        let p = convert(event.locationInWindow, from: nil)
        guard bounds.contains(p) else { return }
        if !downloadButton.isHidden, downloadButton.frame.contains(p) { return }
        if !deleteButton.isHidden, deleteButton.frame.contains(p) { return }
        onRead?()
    }

    func configure(
        chapter: MangaChapter,
        isCurrent: Bool,
        readProgress: (page: Int, count: Int)?,
        offline: MangaOfflineEntry?,
        isDownloading: Bool,
        isQueued: Bool = false,
        onRead: @escaping () -> Void,
        onToggleDownload: @escaping () -> Void,
        onDelete: @escaping () -> Void
    ) {
        self.locked = chapter.locked
        self.onRead = onRead
        self.onToggleDownload = onToggleDownload
        self.onDelete = onDelete

        currentDot.isHidden = !isCurrent
        currentDot.layer?.backgroundColor = GalleryTheme.textPrimary.cgColor
        titleLabel.stringValue = chapter.shortTitle
        titleLabel.font = .systemFont(ofSize: 13.5, weight: isCurrent ? .semibold : .medium)
        titleLabel.textColor = chapter.locked ? GalleryTheme.textMuted : GalleryTheme.textPrimary

        var parts: [String] = []
        if chapter.locked { parts.append("暂未开放") }
        if let readProgress, readProgress.count > 0 {
            if readProgress.page + 1 >= readProgress.count {
                parts.append("已读完")
            } else {
                parts.append("读到 \(readProgress.page + 1) / \(readProgress.count) 页")
            }
        }
        if isQueued {
            parts.append("排队等待下载")
        } else if let offline {
            if offline.isComplete {
                parts.append("已离线 · \(offline.count) 页 · \(offline.formattedSize)")
            } else if isDownloading {
                parts.append("下载中 \(offline.saved) / \(offline.count) 页 · \(offline.formattedSize)")
            } else if offline.saved > 0 {
                parts.append("已暂停 \(offline.saved) / \(offline.count) 页")
            } else {
                parts.append("准备下载")
            }
        }
        metaLabel.stringValue = parts.isEmpty ? "点击阅读或离线缓存" : parts.joined(separator: " · ")
        metaLabel.textColor = GalleryTheme.textSecondary
        divider.layer?.backgroundColor = GalleryTheme.detailDivider.cgColor

        if chapter.locked {
            downloadButton.isHidden = true
            deleteButton.isHidden = true
        } else if let offline, offline.isComplete {
            downloadButton.isHidden = true
            deleteButton.isHidden = false
            deleteButton.isEnabled = true
        } else {
            downloadButton.isHidden = false
            downloadButton.isEnabled = true
            if isDownloading {
                downloadButton.title = "暂停"
                downloadButton.symbol = "pause.circle"
                downloadButton.style = .primary
                deleteButton.isHidden = true
            } else if isQueued {
                downloadButton.title = "排队中"
                downloadButton.symbol = "clock"
                downloadButton.style = .secondary
                deleteButton.isHidden = true
            } else if let offline, offline.saved > 0 {
                downloadButton.title = "继续"
                downloadButton.symbol = "play.circle"
                downloadButton.style = .secondary
                deleteButton.isHidden = false
                deleteButton.isEnabled = true
            } else {
                downloadButton.title = "离线"
                downloadButton.symbol = "arrow.down.circle"
                downloadButton.style = .secondary
                deleteButton.isHidden = true
            }
        }
        downloadButton.needsDisplay = true
        deleteButton.needsDisplay = true
    }
}

/// 独立「看图」原生本机漫画阅读器窗口（暖黑/暖纸单强调色体系、响应式海报墙、发现页自动滚动加载）。
@MainActor
final class MangaWindowController: NSWindowController, NSWindowDelegate, NSCollectionViewDataSource {
    private enum SectionTab: Equatable {
        case shelf
        case offline
        case discover
    }

    private static let titlebarHeight: CGFloat = 28

    let api: MangaAPIClient
    let offlineStore: MangaOfflineStore
    let downloadManager: MangaDownloadManager
    let libraryStore: MangaLibraryStore

    var onRequestAuth: (() -> Void)?
    var onToggleAppearance: (() -> Void)?

    private let dragStrip = GalleryDragStrip()
    private let rootView = NSView()

    // 顶栏（极简浮层胶囊风格，无老式灰框控件）
    private let topbarContainer = NSView()
    private let tabCapsule = GlassCapsule(radius: 17)
    private lazy var shelfTabBtn = BarButton("书架") { [weak self] in self?.switchTab(.shelf) }
    private lazy var offlineTabBtn = BarButton("本机离线") { [weak self] in self?.switchTab(.offline) }
    private lazy var discoverTabBtn = BarButton("发现") { [weak self] in self?.switchTab(.discover) }
    private let searchCapsule = MangaSearchCapsule(frame: .zero)
    private let utilCapsule = GlassCapsule(radius: 17)
    private lazy var reloadBtn = BarButton("刷新书架", symbol: "arrow.clockwise") { [weak self] in self?.refreshCurrentView() }
    private lazy var appearanceBtn = BarButton("切换外观", symbol: GalleryTheme.isLight ? "moon" : "sun.max") { [weak self] in self?.onToggleAppearance?() }

    // 认证/离线状态提示条
    private let bannerView = NSView()
    private let bannerLabel = NSTextField(labelWithString: "")
    private lazy var bannerActionBtn = CapsuleActionButton("登录箱庭", style: .primary, height: 26, fontSize: 12) { [weak self] in
        self?.tapBannerAction()
    }
    private var bannerTriggersLogin = true

    // 发现页图源条
    private let discoverBar = NSView()
    private let discoverSourceCapsule = GlassCapsule(radius: 16)
    private var sourceButtons: [MangaSource: BarButton] = [:]

    // 书架 / 离线 / 发现 主滚动区
    private let browserContainer = NSView()
    private var browserStackTopConstraint: NSLayoutConstraint?
    private let heroContainer = NSView()
    private let heroCoverView = NSImageView()
    private let heroEyebrow = NSTextField(labelWithString: "正在读")
    private let heroTitle = NSTextField(labelWithString: "")
    private let heroProgressLabel = NSTextField(labelWithString: "")
    private let heroProgressBar = CapsuleProgressBar(frame: .zero)
    private lazy var heroResumeBtn = CapsuleActionButton("继续阅读", symbol: "book.open", style: .primary, height: 32, fontSize: 13) { [weak self] in
        self?.tapHeroResume()
    }
    private lazy var heroDetailBtn = CapsuleActionButton("目录与离线", style: .secondary, height: 32, fontSize: 13) { [weak self] in
        self?.tapHeroDetail()
    }

    private let gridScroll = NSScrollView()
    private let gridCollection = NSCollectionView()
    private let emptyLabel = NSTextField(wrappingLabelWithString: "")
    private let discoverSpinner = NSProgressIndicator()

    // 作品详情与下载管理层
    private let detailOverlay = NSView()
    private let detailHeaderBar = NSView()
    private let detailBackCapsule = GlassCapsule(radius: 17)
    private lazy var detailBackBtn = BarButton("返回书架", symbol: "chevron.left", showsTitleWithSymbol: true) { [weak self] in self?.closeDetail() }
    private let detailScroll = NSScrollView()
    private let detailDoc = NSStackView()
    private let detailCoverView = NSImageView()
    private let detailTitleLabel = NSTextField(wrappingLabelWithString: "")
    private let detailMetaLabel = NSTextField(wrappingLabelWithString: "")
    private let detailSynopsisLabel = NSTextField(wrappingLabelWithString: "")
    private lazy var detailStartBtn = CapsuleActionButton("开始阅读", symbol: "book.open", style: .primary, height: 34, fontSize: 13) { [weak self] in
        self?.tapDetailStartReading()
    }
    private lazy var detailPinBtn = CapsuleActionButton("收藏", symbol: "heart", style: .secondary, height: 34, fontSize: 13) { [weak self] in
        self?.tapDetailTogglePin()
    }
    private lazy var detailRefreshBtn = CapsuleActionButton("刷新目录", symbol: "arrow.clockwise", style: .ghost, height: 34, fontSize: 12.5) { [weak self] in
        self?.tapDetailRefreshChapters()
    }
    private let detailGroupBar = NSStackView()
    private lazy var detailSortBtn = CapsuleActionButton("倒序", symbol: "arrow.up.arrow.down", style: .ghost, height: 28, fontSize: 12) { [weak self] in
        self?.tapDetailToggleSort()
    }
    private let detailStatusLabel = NSTextField(wrappingLabelWithString: "")
    private let detailChaptersStack = NSStackView()

    // 阅读器层
    private lazy var readerView = MangaReaderView(libraryStore: libraryStore, offlineStore: offlineStore, api: api)

    // 状态
    private var currentTab: SectionTab = .shelf
    private var currentSource: MangaSource = .copy
    private var displayedBooks: [MangaBook] = []
    private var discoverPage = 1
    private var discoverHasMore = false
    private var discoverLoading = false
    private var discoverTask: Task<Void, Never>?

    private var activeDetailBook: MangaBook?
    private var activeDetailChapters: [MangaChapter] = []
    private var activeDetailGroup: String = MangaChapterGroup.serial.rawValue
    private var activeDetailReversed = false
    private var detailTask: Task<Void, Never>?
    private var heroCoverTask: Task<Void, Never>?
    private var detailCoverTask: Task<Void, Never>?
    private var started = false
    private var lastGridWidth: CGFloat = 0

    init(
        authProvider: (any GalleryAuthSessionProvider)? = nil,
        offlineStore: MangaOfflineStore = MangaOfflineStore(),
        libraryDirectory: URL = MangaLibraryStore.defaultDirectory
    ) {
        let client = MangaAPIClient(authProvider: authProvider)
        self.api = client
        self.offlineStore = offlineStore
        self.downloadManager = MangaDownloadManager(store: offlineStore, api: client)
        self.libraryStore = MangaLibraryStore(api: client, offlineStore: offlineStore, storageDirectory: libraryDirectory)

        let window = NSWindow(
            contentRect: NSRect(x: 0, y: 0, width: 1080, height: 760),
            styleMask: [.titled, .closable, .miniaturizable, .resizable, .fullSizeContentView],
            backing: .buffered,
            defer: false
        )
        window.title = "本机漫画"
        window.titleVisibility = .hidden
        window.titlebarAppearsTransparent = true
        window.isMovableByWindowBackground = false
        window.isReleasedWhenClosed = false
        window.minSize = NSSize(width: 720, height: 520)
        window.collectionBehavior.insert(.fullScreenPrimary)
        window.center()
        window.setFrameAutosaveName("GalleryMangaWindow")
        super.init(window: window)
        window.delegate = self

        buildUI(in: window)
        bindStores()
        applyTheme()
        updateTabButtons()
    }

    required init?(coder: NSCoder) { fatalError() }

    deinit {
        NotificationCenter.default.removeObserver(self)
    }

    private var downloadReloadWork: DispatchWorkItem?

    private func scheduleThrottledDownloadReload() {
        guard downloadReloadWork == nil else { return }
        let work = DispatchWorkItem { [weak self] in
            self?.downloadReloadWork = nil
            self?.reloadVisibleUI()
        }
        downloadReloadWork = work
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.15, execute: work)
    }

    private func bindStores() {
        downloadManager.onChange = { [weak self] in
            self?.scheduleThrottledDownloadReload()
        }
        downloadManager.onAuthRequired = { [weak self] in
            self?.showBanner("登录已过期或未登录，下载已暂停", showLoginButton: true)
        }
        libraryStore.onChange = { [weak self] in
            self?.reloadVisibleUI()
        }
        readerView.onClose = { [weak self] in
            self?.closeReader()
        }
        readerView.onProgressUpdated = { [weak self] updated in
            guard let self else { return }
            if self.activeDetailBook?.id == updated.id {
                self.activeDetailBook = updated
                self.renderDetailChapters()
            }
            self.reloadGrid()
        }
        readerView.onAuthRequired = { [weak self] in
            self?.onRequestAuth?()
        }
    }

    // MARK: - 界面搭建

    private func buildUI(in window: NSWindow) {
        rootView.frame = window.contentRect(forFrameRect: window.frame)
        rootView.wantsLayer = true
        rootView.autoresizingMask = [.width, .height]
        window.contentView = rootView

        buildTopbar()
        buildBanner()
        buildBrowser()
        buildDetailOverlay()
        buildReaderOverlay()

        dragStrip.translatesAutoresizingMaskIntoConstraints = false
        rootView.addSubview(dragStrip)

        NSLayoutConstraint.activate([
            dragStrip.topAnchor.constraint(equalTo: rootView.topAnchor),
            dragStrip.leadingAnchor.constraint(equalTo: rootView.leadingAnchor),
            dragStrip.trailingAnchor.constraint(equalTo: rootView.trailingAnchor),
            dragStrip.heightAnchor.constraint(equalToConstant: Self.titlebarHeight),
        ])
    }

    private func buildTopbar() {
        topbarContainer.translatesAutoresizingMaskIntoConstraints = false
        rootView.addSubview(topbarContainer)

        tabCapsule.translatesAutoresizingMaskIntoConstraints = false
        let tabStack = NSStackView(views: [shelfTabBtn, offlineTabBtn, discoverTabBtn])
        tabStack.orientation = .horizontal
        tabStack.spacing = 2
        tabStack.translatesAutoresizingMaskIntoConstraints = false
        tabCapsule.addSubview(tabStack)

        for btn in [shelfTabBtn, offlineTabBtn, discoverTabBtn] {
            btn.translatesAutoresizingMaskIntoConstraints = false
            NSLayoutConstraint.activate([
                btn.heightAnchor.constraint(equalToConstant: BarButton.height),
                btn.widthAnchor.constraint(equalToConstant: btn.fittingWidth),
            ])
        }

        searchCapsule.placeholderString = "搜索书架或漫画"
        searchCapsule.translatesAutoresizingMaskIntoConstraints = false
        searchCapsule.onChange = { [weak self] _ in
            guard let self, self.currentTab != .discover else { return }
            self.reloadGrid()
        }
        searchCapsule.onSubmit = { [weak self] _ in
            guard let self else { return }
            if self.currentTab == .discover {
                self.loadDiscover(page: 1, append: false)
            } else {
                self.reloadGrid()
            }
        }

        utilCapsule.translatesAutoresizingMaskIntoConstraints = false
        let utilStack = NSStackView(views: [reloadBtn, appearanceBtn])
        utilStack.orientation = .horizontal
        utilStack.spacing = 2
        utilStack.translatesAutoresizingMaskIntoConstraints = false
        utilCapsule.addSubview(utilStack)
        for btn in [reloadBtn, appearanceBtn] {
            btn.translatesAutoresizingMaskIntoConstraints = false
            NSLayoutConstraint.activate([
                btn.heightAnchor.constraint(equalToConstant: BarButton.height),
                btn.widthAnchor.constraint(equalToConstant: 30),
            ])
        }

        topbarContainer.addSubview(tabCapsule)
        topbarContainer.addSubview(searchCapsule)
        topbarContainer.addSubview(utilCapsule)

        NSLayoutConstraint.activate([
            topbarContainer.topAnchor.constraint(equalTo: rootView.topAnchor, constant: Self.titlebarHeight + 4),
            topbarContainer.leadingAnchor.constraint(equalTo: rootView.leadingAnchor, constant: 20),
            topbarContainer.trailingAnchor.constraint(equalTo: rootView.trailingAnchor, constant: -20),
            topbarContainer.heightAnchor.constraint(equalToConstant: 36),

            tabCapsule.leadingAnchor.constraint(equalTo: topbarContainer.leadingAnchor),
            tabCapsule.centerYAnchor.constraint(equalTo: topbarContainer.centerYAnchor),
            tabCapsule.heightAnchor.constraint(equalToConstant: 36),

            tabStack.leadingAnchor.constraint(equalTo: tabCapsule.leadingAnchor, constant: 4),
            tabStack.trailingAnchor.constraint(equalTo: tabCapsule.trailingAnchor, constant: -4),
            tabStack.centerYAnchor.constraint(equalTo: tabCapsule.centerYAnchor),

            utilCapsule.trailingAnchor.constraint(equalTo: topbarContainer.trailingAnchor),
            utilCapsule.centerYAnchor.constraint(equalTo: topbarContainer.centerYAnchor),
            utilCapsule.heightAnchor.constraint(equalToConstant: 36),

            utilStack.leadingAnchor.constraint(equalTo: utilCapsule.leadingAnchor, constant: 4),
            utilStack.trailingAnchor.constraint(equalTo: utilCapsule.trailingAnchor, constant: -4),
            utilStack.centerYAnchor.constraint(equalTo: utilCapsule.centerYAnchor),

            searchCapsule.trailingAnchor.constraint(equalTo: utilCapsule.leadingAnchor, constant: -8),
            searchCapsule.centerYAnchor.constraint(equalTo: topbarContainer.centerYAnchor),
            searchCapsule.widthAnchor.constraint(equalToConstant: 236),
            searchCapsule.heightAnchor.constraint(equalToConstant: 34),
        ])
    }

    private func buildBanner() {
        bannerView.wantsLayer = true
        bannerView.layer?.cornerRadius = 12
        bannerView.layer?.cornerCurve = .continuous
        bannerView.layer?.borderWidth = 0.5
        bannerView.isHidden = true
        bannerView.translatesAutoresizingMaskIntoConstraints = false

        bannerLabel.font = .systemFont(ofSize: 12.5, weight: .medium)
        bannerLabel.lineBreakMode = .byTruncatingTail
        bannerLabel.translatesAutoresizingMaskIntoConstraints = false

        bannerActionBtn.horizontalPadding = 12
        bannerActionBtn.translatesAutoresizingMaskIntoConstraints = false

        bannerView.addSubview(bannerLabel)
        bannerView.addSubview(bannerActionBtn)
        rootView.addSubview(bannerView)

        NSLayoutConstraint.activate([
            bannerView.topAnchor.constraint(equalTo: topbarContainer.bottomAnchor, constant: 10),
            bannerView.leadingAnchor.constraint(equalTo: rootView.leadingAnchor, constant: 20),
            bannerView.trailingAnchor.constraint(equalTo: rootView.trailingAnchor, constant: -20),
            bannerView.heightAnchor.constraint(equalToConstant: 38),

            bannerLabel.leadingAnchor.constraint(equalTo: bannerView.leadingAnchor, constant: 14),
            bannerLabel.centerYAnchor.constraint(equalTo: bannerView.centerYAnchor),
            bannerLabel.trailingAnchor.constraint(lessThanOrEqualTo: bannerActionBtn.leadingAnchor, constant: -12),

            bannerActionBtn.trailingAnchor.constraint(equalTo: bannerView.trailingAnchor, constant: -10),
            bannerActionBtn.centerYAnchor.constraint(equalTo: bannerView.centerYAnchor),
        ])
    }

    private func buildBrowser() {
        browserContainer.translatesAutoresizingMaskIntoConstraints = false
        rootView.addSubview(browserContainer)

        // 发现页图源条
        discoverBar.isHidden = true
        discoverBar.translatesAutoresizingMaskIntoConstraints = false
        discoverSourceCapsule.translatesAutoresizingMaskIntoConstraints = false
        let srcStack = NSStackView()
        srcStack.orientation = .horizontal
        srcStack.spacing = 2
        srcStack.translatesAutoresizingMaskIntoConstraints = false
        for source in MangaSource.allCases {
            let btn = BarButton(source.displayName) { [weak self] in
                self?.selectDiscoverSource(source)
            }
            btn.translatesAutoresizingMaskIntoConstraints = false
            NSLayoutConstraint.activate([
                btn.heightAnchor.constraint(equalToConstant: BarButton.height),
                btn.widthAnchor.constraint(equalToConstant: btn.fittingWidth),
            ])
            sourceButtons[source] = btn
            srcStack.addArrangedSubview(btn)
        }
        discoverSourceCapsule.addSubview(srcStack)
        discoverBar.addSubview(discoverSourceCapsule)

        // 最近在读 Hero 条（暖黑/暖纸单强调色体系）
        heroContainer.wantsLayer = true
        heroContainer.layer?.cornerRadius = 16
        heroContainer.layer?.cornerCurve = .continuous
        heroContainer.layer?.borderWidth = 0.5
        heroContainer.isHidden = true
        heroContainer.translatesAutoresizingMaskIntoConstraints = false

        heroCoverView.wantsLayer = true
        heroCoverView.layer?.cornerRadius = 8
        heroCoverView.layer?.cornerCurve = .continuous
        heroCoverView.layer?.masksToBounds = true
        heroCoverView.imageScaling = .scaleProportionallyUpOrDown
        heroCoverView.translatesAutoresizingMaskIntoConstraints = false

        heroEyebrow.font = .systemFont(ofSize: 11, weight: .semibold)
        heroEyebrow.translatesAutoresizingMaskIntoConstraints = false

        heroTitle.font = .systemFont(ofSize: 17, weight: .semibold)
        heroTitle.lineBreakMode = .byTruncatingTail
        heroTitle.translatesAutoresizingMaskIntoConstraints = false

        heroProgressLabel.font = .monospacedDigitSystemFont(ofSize: 12, weight: .regular)
        heroProgressLabel.lineBreakMode = .byTruncatingTail
        heroProgressLabel.translatesAutoresizingMaskIntoConstraints = false

        heroProgressBar.translatesAutoresizingMaskIntoConstraints = false
        heroResumeBtn.translatesAutoresizingMaskIntoConstraints = false
        heroDetailBtn.translatesAutoresizingMaskIntoConstraints = false

        for v in [heroCoverView, heroEyebrow, heroTitle, heroProgressLabel, heroProgressBar, heroResumeBtn, heroDetailBtn] as [NSView] {
            heroContainer.addSubview(v)
        }

        // 响应式海报墙网格
        let flow = NSCollectionViewFlowLayout()
        flow.itemSize = NSSize(width: 152, height: 248)
        flow.minimumInteritemSpacing = 14
        flow.minimumLineSpacing = 20
        flow.sectionInset = NSEdgeInsets(top: 12, left: 20, bottom: 32, right: 20)

        gridCollection.collectionViewLayout = flow
        gridCollection.register(MangaCoverCollectionItem.self, forItemWithIdentifier: MangaCoverCollectionItem.reuseID)
        gridCollection.dataSource = self
        gridCollection.backgroundColors = [.clear]
        gridCollection.isSelectable = false

        gridScroll.documentView = gridCollection
        gridScroll.drawsBackground = false
        gridScroll.borderType = .noBorder
        gridScroll.hasVerticalScroller = true
        gridScroll.scrollerStyle = .overlay
        gridScroll.autohidesScrollers = true
        gridScroll.translatesAutoresizingMaskIntoConstraints = false
        gridScroll.contentView.postsBoundsChangedNotifications = true
        NotificationCenter.default.addObserver(
            self,
            selector: #selector(handleGridScroll),
            name: NSView.boundsDidChangeNotification,
            object: gridScroll.contentView
        )

        emptyLabel.font = .systemFont(ofSize: 13.5, weight: .regular)
        emptyLabel.alignment = .center
        emptyLabel.isHidden = true
        emptyLabel.translatesAutoresizingMaskIntoConstraints = false

        discoverSpinner.style = .spinning
        discoverSpinner.controlSize = .small
        discoverSpinner.isDisplayedWhenStopped = false
        discoverSpinner.translatesAutoresizingMaskIntoConstraints = false

        let browserStack = NSStackView(views: [discoverBar, heroContainer, gridScroll])
        browserStack.orientation = .vertical
        browserStack.alignment = .leading
        browserStack.spacing = 12
        browserStack.translatesAutoresizingMaskIntoConstraints = false
        browserContainer.addSubview(browserStack)
        browserContainer.addSubview(emptyLabel)
        browserContainer.addSubview(discoverSpinner)

        let topConstraint = browserStack.topAnchor.constraint(equalTo: browserContainer.topAnchor, constant: 0)
        browserStackTopConstraint = topConstraint

        NSLayoutConstraint.activate([
            browserContainer.topAnchor.constraint(equalTo: topbarContainer.bottomAnchor, constant: 12),
            browserContainer.leadingAnchor.constraint(equalTo: rootView.leadingAnchor),
            browserContainer.trailingAnchor.constraint(equalTo: rootView.trailingAnchor),
            browserContainer.bottomAnchor.constraint(equalTo: rootView.bottomAnchor),

            topConstraint,
            browserStack.leadingAnchor.constraint(equalTo: browserContainer.leadingAnchor),
            browserStack.trailingAnchor.constraint(equalTo: browserContainer.trailingAnchor),
            browserStack.bottomAnchor.constraint(equalTo: browserContainer.bottomAnchor),

            discoverBar.leadingAnchor.constraint(equalTo: browserStack.leadingAnchor, constant: 20),
            discoverBar.trailingAnchor.constraint(equalTo: browserStack.trailingAnchor, constant: -20),
            discoverBar.heightAnchor.constraint(equalToConstant: 36),

            discoverSourceCapsule.leadingAnchor.constraint(equalTo: discoverBar.leadingAnchor),
            discoverSourceCapsule.centerYAnchor.constraint(equalTo: discoverBar.centerYAnchor),
            discoverSourceCapsule.heightAnchor.constraint(equalToConstant: 34),

            srcStack.leadingAnchor.constraint(equalTo: discoverSourceCapsule.leadingAnchor, constant: 4),
            srcStack.trailingAnchor.constraint(equalTo: discoverSourceCapsule.trailingAnchor, constant: -4),
            srcStack.centerYAnchor.constraint(equalTo: discoverSourceCapsule.centerYAnchor),

            heroContainer.leadingAnchor.constraint(equalTo: browserStack.leadingAnchor, constant: 20),
            heroContainer.trailingAnchor.constraint(equalTo: browserStack.trailingAnchor, constant: -20),
            heroContainer.heightAnchor.constraint(equalToConstant: 124),

            heroCoverView.leadingAnchor.constraint(equalTo: heroContainer.leadingAnchor, constant: 14),
            heroCoverView.centerYAnchor.constraint(equalTo: heroContainer.centerYAnchor),
            heroCoverView.widthAnchor.constraint(equalToConstant: 72),
            heroCoverView.heightAnchor.constraint(equalToConstant: 96),

            heroEyebrow.topAnchor.constraint(equalTo: heroContainer.topAnchor, constant: 15),
            heroEyebrow.leadingAnchor.constraint(equalTo: heroCoverView.trailingAnchor, constant: 16),

            heroTitle.topAnchor.constraint(equalTo: heroEyebrow.bottomAnchor, constant: 3),
            heroTitle.leadingAnchor.constraint(equalTo: heroCoverView.trailingAnchor, constant: 16),
            heroTitle.trailingAnchor.constraint(lessThanOrEqualTo: heroResumeBtn.leadingAnchor, constant: -16),

            heroProgressLabel.topAnchor.constraint(equalTo: heroTitle.bottomAnchor, constant: 5),
            heroProgressLabel.leadingAnchor.constraint(equalTo: heroCoverView.trailingAnchor, constant: 16),
            heroProgressLabel.trailingAnchor.constraint(lessThanOrEqualTo: heroResumeBtn.leadingAnchor, constant: -16),

            heroProgressBar.topAnchor.constraint(equalTo: heroProgressLabel.bottomAnchor, constant: 8),
            heroProgressBar.leadingAnchor.constraint(equalTo: heroCoverView.trailingAnchor, constant: 16),
            heroProgressBar.widthAnchor.constraint(equalToConstant: 220),
            heroProgressBar.heightAnchor.constraint(equalToConstant: 6),

            heroResumeBtn.centerYAnchor.constraint(equalTo: heroContainer.centerYAnchor),
            heroResumeBtn.trailingAnchor.constraint(equalTo: heroDetailBtn.leadingAnchor, constant: -8),

            heroDetailBtn.centerYAnchor.constraint(equalTo: heroContainer.centerYAnchor),
            heroDetailBtn.trailingAnchor.constraint(equalTo: heroContainer.trailingAnchor, constant: -16),

            gridScroll.leadingAnchor.constraint(equalTo: browserStack.leadingAnchor),
            gridScroll.trailingAnchor.constraint(equalTo: browserStack.trailingAnchor),

            emptyLabel.centerXAnchor.constraint(equalTo: gridScroll.centerXAnchor),
            emptyLabel.centerYAnchor.constraint(equalTo: gridScroll.centerYAnchor),
            emptyLabel.widthAnchor.constraint(lessThanOrEqualToConstant: 420),

            discoverSpinner.centerXAnchor.constraint(equalTo: browserContainer.centerXAnchor),
            discoverSpinner.bottomAnchor.constraint(equalTo: browserContainer.bottomAnchor, constant: -12),
        ])
    }

    private func buildDetailOverlay() {
        detailOverlay.wantsLayer = true
        detailOverlay.isHidden = true
        detailOverlay.translatesAutoresizingMaskIntoConstraints = false
        rootView.addSubview(detailOverlay)

        detailHeaderBar.translatesAutoresizingMaskIntoConstraints = false
        detailBackCapsule.translatesAutoresizingMaskIntoConstraints = false
        detailBackBtn.translatesAutoresizingMaskIntoConstraints = false
        detailBackCapsule.addSubview(detailBackBtn)
        detailHeaderBar.addSubview(detailBackCapsule)
        detailOverlay.addSubview(detailHeaderBar)

        detailDoc.orientation = .vertical
        detailDoc.alignment = .leading
        detailDoc.spacing = 16
        detailDoc.edgeInsets = NSEdgeInsets(top: 10, left: 24, bottom: 28, right: 24)
        detailDoc.translatesAutoresizingMaskIntoConstraints = false

        // 详情头
        let headRow = NSStackView()
        headRow.orientation = .horizontal
        headRow.alignment = .top
        headRow.spacing = 20
        headRow.translatesAutoresizingMaskIntoConstraints = false

        detailCoverView.wantsLayer = true
        detailCoverView.layer?.cornerRadius = GalleryTheme.tileRadius
        detailCoverView.layer?.cornerCurve = .continuous
        detailCoverView.layer?.masksToBounds = true
        detailCoverView.imageScaling = .scaleProportionallyUpOrDown
        detailCoverView.translatesAutoresizingMaskIntoConstraints = false

        detailTitleLabel.font = .systemFont(ofSize: 21, weight: .semibold)
        detailMetaLabel.font = .systemFont(ofSize: 12.5, weight: .regular)
        detailSynopsisLabel.font = .systemFont(ofSize: 13, weight: .regular)
        detailSynopsisLabel.maximumNumberOfLines = 4

        let actionRow = NSStackView(views: [detailStartBtn, detailPinBtn, detailRefreshBtn])
        actionRow.orientation = .horizontal
        actionRow.spacing = 8

        let metaCol = NSStackView(views: [detailTitleLabel, detailMetaLabel, actionRow, detailSynopsisLabel])
        metaCol.orientation = .vertical
        metaCol.alignment = .leading
        metaCol.spacing = 9

        headRow.addArrangedSubview(detailCoverView)
        headRow.addArrangedSubview(metaCol)

        // 分组与排序条
        let groupRow = NSStackView()
        groupRow.orientation = .horizontal
        groupRow.alignment = .centerY
        groupRow.spacing = 8
        groupRow.translatesAutoresizingMaskIntoConstraints = false

        detailGroupBar.orientation = .horizontal
        detailGroupBar.spacing = 6

        let spacer = NSView()
        spacer.setContentHuggingPriority(.defaultLow, for: .horizontal)

        groupRow.addArrangedSubview(detailGroupBar)
        groupRow.addArrangedSubview(spacer)
        groupRow.addArrangedSubview(detailSortBtn)

        detailStatusLabel.font = .systemFont(ofSize: 12.5, weight: .regular)
        detailStatusLabel.isHidden = true

        detailChaptersStack.orientation = .vertical
        detailChaptersStack.alignment = .leading
        detailChaptersStack.spacing = 0
        detailChaptersStack.translatesAutoresizingMaskIntoConstraints = false

        detailDoc.addArrangedSubview(headRow)
        detailDoc.addArrangedSubview(groupRow)
        detailDoc.addArrangedSubview(detailStatusLabel)
        detailDoc.addArrangedSubview(detailChaptersStack)

        let flippedClip = FlippedDetailClipView()
        flippedClip.translatesAutoresizingMaskIntoConstraints = false
        flippedClip.addSubview(detailDoc)

        detailScroll.documentView = flippedClip
        detailScroll.drawsBackground = false
        detailScroll.borderType = .noBorder
        detailScroll.hasVerticalScroller = true
        detailScroll.scrollerStyle = .overlay
        detailScroll.autohidesScrollers = true
        detailScroll.translatesAutoresizingMaskIntoConstraints = false
        detailOverlay.addSubview(detailScroll)

        NSLayoutConstraint.activate([
            detailOverlay.topAnchor.constraint(equalTo: rootView.topAnchor),
            detailOverlay.leadingAnchor.constraint(equalTo: rootView.leadingAnchor),
            detailOverlay.trailingAnchor.constraint(equalTo: rootView.trailingAnchor),
            detailOverlay.bottomAnchor.constraint(equalTo: rootView.bottomAnchor),

            detailHeaderBar.topAnchor.constraint(equalTo: detailOverlay.topAnchor, constant: Self.titlebarHeight + 4),
            detailHeaderBar.leadingAnchor.constraint(equalTo: detailOverlay.leadingAnchor, constant: 20),
            detailHeaderBar.trailingAnchor.constraint(equalTo: detailOverlay.trailingAnchor, constant: -20),
            detailHeaderBar.heightAnchor.constraint(equalToConstant: 36),

            detailBackCapsule.leadingAnchor.constraint(equalTo: detailHeaderBar.leadingAnchor),
            detailBackCapsule.centerYAnchor.constraint(equalTo: detailHeaderBar.centerYAnchor),
            detailBackCapsule.heightAnchor.constraint(equalToConstant: 36),

            detailBackBtn.leadingAnchor.constraint(equalTo: detailBackCapsule.leadingAnchor, constant: 4),
            detailBackBtn.trailingAnchor.constraint(equalTo: detailBackCapsule.trailingAnchor, constant: -4),
            detailBackBtn.centerYAnchor.constraint(equalTo: detailBackCapsule.centerYAnchor),
            detailBackBtn.widthAnchor.constraint(equalToConstant: detailBackBtn.fittingWidth),
            detailBackBtn.heightAnchor.constraint(equalToConstant: BarButton.height),

            detailScroll.topAnchor.constraint(equalTo: detailHeaderBar.bottomAnchor, constant: 10),
            detailScroll.leadingAnchor.constraint(equalTo: detailOverlay.leadingAnchor),
            detailScroll.trailingAnchor.constraint(equalTo: detailOverlay.trailingAnchor),
            detailScroll.bottomAnchor.constraint(equalTo: detailOverlay.bottomAnchor),

            flippedClip.widthAnchor.constraint(equalTo: detailScroll.widthAnchor),
            detailDoc.topAnchor.constraint(equalTo: flippedClip.topAnchor),
            detailDoc.leadingAnchor.constraint(equalTo: flippedClip.leadingAnchor),
            detailDoc.trailingAnchor.constraint(equalTo: flippedClip.trailingAnchor),
            detailDoc.bottomAnchor.constraint(equalTo: flippedClip.bottomAnchor),

            detailCoverView.widthAnchor.constraint(equalToConstant: 120),
            detailCoverView.heightAnchor.constraint(equalToConstant: 160),

            headRow.widthAnchor.constraint(equalTo: detailDoc.widthAnchor, constant: -48),
            groupRow.widthAnchor.constraint(equalTo: detailDoc.widthAnchor, constant: -48),
            detailChaptersStack.widthAnchor.constraint(equalTo: detailDoc.widthAnchor, constant: -48),
        ])
    }

    private func buildReaderOverlay() {
        readerView.isHidden = true
        readerView.translatesAutoresizingMaskIntoConstraints = false
        rootView.addSubview(readerView)
        NSLayoutConstraint.activate([
            readerView.topAnchor.constraint(equalTo: rootView.topAnchor),
            readerView.leadingAnchor.constraint(equalTo: rootView.leadingAnchor),
            readerView.trailingAnchor.constraint(equalTo: rootView.trailingAnchor),
            readerView.bottomAnchor.constraint(equalTo: rootView.bottomAnchor),
        ])
    }

    // MARK: - 响应式海报墙排版与滚动加载

    private func updateResponsiveGridLayout(force: Bool = false) {
        let width = gridScroll.contentSize.width
        guard width > 120, (force || abs(width - lastGridWidth) > 2),
              let flow = gridCollection.collectionViewLayout as? NSCollectionViewFlowLayout else { return }
        lastGridWidth = width
        let insetX: CGFloat = 20
        let gap: CGFloat = 14
        let avail = max(140, width - insetX * 2)
        let cols = max(2, min(8, Int(floor((avail + gap) / (152 + gap)))))
        let itemW = floor((avail - gap * CGFloat(cols - 1)) / CGFloat(cols))
        let coverH = round(itemW * 4.0 / 3.0)
        flow.itemSize = NSSize(width: itemW, height: coverH + 44)
        flow.invalidateLayout()
    }

    func windowDidResize(_ notification: Notification) {
        updateResponsiveGridLayout()
    }

    @objc private func handleGridScroll() {
        guard currentTab == .discover, discoverHasMore, !discoverLoading else { return }
        let vis = gridScroll.documentVisibleRect
        let docH = gridCollection.frame.height
        if docH > 0 && docH - vis.maxY < 320 {
            loadDiscover(page: discoverPage + 1, append: true)
        }
    }

    // MARK: - 生命周期与主题

    func startIfNeeded() {
        updateResponsiveGridLayout(force: true)
        if !started {
            started = true
            reloadGrid()
            syncShelfFromServer()
        } else {
            reloadVisibleUI()
        }
    }

    func handleAuthStatusChanged() {
        syncShelfFromServer()
    }

    func applyTheme() {
        window?.appearance = GalleryTheme.appearance
        window?.backgroundColor = GalleryTheme.ink
        rootView.layer?.backgroundColor = GalleryTheme.ink.cgColor
        detailOverlay.layer?.backgroundColor = GalleryTheme.detailSurface.cgColor
        tabCapsule.applyTheme()
        utilCapsule.applyTheme()
        discoverSourceCapsule.applyTheme()
        detailBackCapsule.applyTheme()
        searchCapsule.applyTheme()
        appearanceBtn.symbol = GalleryTheme.isLight ? "moon" : "sun.max"
        appearanceBtn.needsDisplay = true
        reloadBtn.needsDisplay = true
        for b in [shelfTabBtn, offlineTabBtn, discoverTabBtn, detailBackBtn] { b.needsDisplay = true }
        for b in sourceButtons.values { b.needsDisplay = true }

        bannerView.layer?.backgroundColor = GalleryTheme.chipFill.cgColor
        bannerView.layer?.borderColor = GalleryTheme.chipBorder.cgColor
        bannerLabel.textColor = GalleryTheme.textPrimary
        bannerActionBtn.needsDisplay = true

        heroContainer.layer?.backgroundColor = GalleryTheme.chipFill.cgColor
        heroContainer.layer?.borderColor = GalleryTheme.chipBorder.cgColor
        heroCoverView.layer?.backgroundColor = GalleryTheme.tilePlaceholder.cgColor
        heroEyebrow.textColor = GalleryTheme.textMuted
        heroTitle.textColor = GalleryTheme.textPrimary
        heroProgressLabel.textColor = GalleryTheme.textSecondary
        heroProgressBar.needsDisplay = true
        heroResumeBtn.needsDisplay = true
        heroDetailBtn.needsDisplay = true
        emptyLabel.textColor = GalleryTheme.textSecondary
        discoverSpinner.appearance = GalleryTheme.appearance

        detailCoverView.layer?.backgroundColor = GalleryTheme.tilePlaceholder.cgColor
        detailTitleLabel.textColor = GalleryTheme.textPrimary
        detailMetaLabel.textColor = GalleryTheme.textSecondary
        detailSynopsisLabel.textColor = GalleryTheme.textSecondary
        detailStatusLabel.textColor = GalleryTheme.textSecondary
        for b in [detailStartBtn, detailPinBtn, detailRefreshBtn, detailSortBtn] { b.needsDisplay = true }

        readerView.applyTheme()
        gridCollection.reloadData()
        if !detailOverlay.isHidden { renderDetailChapters() }
    }

    func windowWillClose(_ notification: Notification) {
        if !readerView.isHidden {
            readerView.persistProgressNow()
        }
    }

    // MARK: - 导航与数据同步

    private func switchTab(_ tab: SectionTab) {
        currentTab = tab
        updateTabButtons()
        discoverBar.isHidden = (tab != .discover)
        if tab == .discover {
            loadDiscover(page: 1, append: false)
        } else {
            discoverSpinner.stopAnimation(nil)
            reloadGrid()
            if tab == .shelf { syncShelfFromServer() }
        }
    }

    private func updateTabButtons() {
        shelfTabBtn.isOn = (currentTab == .shelf)
        offlineTabBtn.isOn = (currentTab == .offline)
        discoverTabBtn.isOn = (currentTab == .discover)
        for (source, btn) in sourceButtons {
            btn.isOn = (source == currentSource)
        }
    }

    private func refreshCurrentView() {
        if !detailOverlay.isHidden, let book = activeDetailBook {
            loadDetail(for: book)
        } else if currentTab == .discover {
            loadDiscover(page: 1, append: false)
        } else {
            syncShelfFromServer()
        }
    }

    func syncShelfFromServer() {
        Task { @MainActor [weak self] in
            guard let self else { return }
            do {
                _ = try await self.libraryStore.syncShelf()
                self.hideBanner()
                self.reloadGrid()
            } catch let err as GalleryError {
                if err.status == 401 || err.status == 403 {
                    self.showBanner("尚未登录箱庭，当前仅显示本机记录与已下载漫画", showLoginButton: true)
                } else {
                    self.showBanner("当前离线或连接失败，已切换至本机书架（\(err.message)）", showLoginButton: false)
                }
                self.reloadGrid()
            } catch {
                self.showBanner("同步书架失败，当前显示本机书架", showLoginButton: false)
                self.reloadGrid()
            }
        }
    }

    func refreshFromMenu() {
        refreshCurrentView()
    }

    func focusSearchFromMenu() {
        if currentTab != .discover {
            switchTab(.discover)
        }
        searchCapsule.focus()
    }

    private func showBanner(_ text: String, showLoginButton: Bool) {
        bannerLabel.stringValue = text
        bannerTriggersLogin = showLoginButton
        bannerActionBtn.title = showLoginButton ? "登录箱庭" : "重试同步"
        bannerView.isHidden = false
        browserStackTopConstraint?.constant = 46
    }

    private func hideBanner() {
        bannerView.isHidden = true
        browserStackTopConstraint?.constant = 0
    }

    private func tapBannerAction() {
        if bannerTriggersLogin {
            onRequestAuth?()
        } else {
            syncShelfFromServer()
        }
    }

    private func reloadVisibleUI() {
        reloadGrid()
        if !detailOverlay.isHidden {
            renderDetailChapters()
        }
    }

    private func reloadGrid() {
        guard currentTab != .discover else { return }
        updateResponsiveGridLayout()
        let query = searchCapsule.stringValue.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        let base = currentTab == .offline ? libraryStore.offlineBooks() : libraryStore.allBooks()
        if query.isEmpty {
            displayedBooks = base
        } else {
            displayedBooks = base.filter { $0.title.lowercased().contains(query) }
        }

        if currentTab == .shelf, query.isEmpty, let recent = libraryStore.recentBooks().first, let pos = recent.progress {
            heroContainer.isHidden = false
            heroEyebrow.stringValue = recent.pinned ? "已收藏 · 正在读" : "正在读"
            heroTitle.stringValue = recent.title
            heroProgressLabel.stringValue = pos.displayText
            heroProgressBar.progress = CGFloat(pos.percent) / 100.0
            loadHeroCover(bookID: recent.id)
        } else {
            heroContainer.isHidden = true
        }

        if displayedBooks.isEmpty {
            emptyLabel.isHidden = false
            if currentTab == .offline {
                emptyLabel.stringValue = "本机还没有离线下载的漫画。\n在书架或发现页点开任意漫画即可按话下载，下载中断也会保留连续页面。"
            } else if !query.isEmpty {
                emptyLabel.stringValue = "书架里没有找到「\(searchCapsule.stringValue)」，可切到「发现」在图源中搜索。"
            } else {
                emptyLabel.stringValue = "书架暂时为空。\n可点「发现」浏览图源，或登录箱庭同步已有书架。"
            }
        } else {
            emptyLabel.isHidden = true
        }
        gridCollection.reloadData()
    }

    private func loadHeroCover(bookID: Int) {
        heroCoverTask?.cancel()
        heroCoverView.image = nil
        let cacheID = "manga:cover:\(bookID)"
        if let cached = GalleryImages.shared.anyCached(cacheID) {
            heroCoverView.image = NSImage(cgImage: cached, size: NSSize(width: cached.width, height: cached.height))
            return
        }
        let path = api.coverPath(bookID: bookID)
        heroCoverTask = Task { @MainActor [weak self] in
            let cg = await GalleryImages.shared.load(path, cacheID: cacheID, maxPixel: 360)
            guard let self, let cg, !Task.isCancelled else { return }
            self.heroCoverView.image = NSImage(cgImage: cg, size: NSSize(width: cg.width, height: cg.height))
        }
    }

    // MARK: - 发现页（滚动自动加载更多）

    private func selectDiscoverSource(_ source: MangaSource) {
        currentSource = source
        updateTabButtons()
        loadDiscover(page: 1, append: false)
    }

    private func loadDiscover(page: Int, append: Bool) {
        discoverTask?.cancel()
        heroContainer.isHidden = true
        updateResponsiveGridLayout()
        let query = searchCapsule.stringValue.trimmingCharacters(in: .whitespacesAndNewlines)
        discoverLoading = true
        if !append {
            displayedBooks = []
            gridCollection.reloadData()
            emptyLabel.stringValue = "正在加载 \(currentSource.displayName)…"
            emptyLabel.isHidden = false
        } else {
            discoverSpinner.startAnimation(nil)
        }

        let source = currentSource
        discoverTask = Task { @MainActor [weak self] in
            guard let self else { return }
            defer {
                self.discoverLoading = false
                self.discoverSpinner.stopAnimation(nil)
            }
            do {
                let res = try await self.api.fetchCatalog(source: source, page: page, query: query)
                guard !Task.isCancelled else { return }
                let mapped = res.items.map { item -> MangaBook in
                    self.libraryStore.book(id: item.id) ?? MangaBook(id: item.id, title: item.title, lang: source.rawValue)
                }
                if append {
                    let existing = Set(self.displayedBooks.map(\.id))
                    self.displayedBooks.append(contentsOf: mapped.filter { !existing.contains($0.id) })
                } else {
                    self.displayedBooks = mapped
                }
                self.discoverPage = page
                self.discoverHasMore = res.more && !res.items.isEmpty
                self.emptyLabel.isHidden = !self.displayedBooks.isEmpty
                if self.displayedBooks.isEmpty {
                    self.emptyLabel.stringValue = "没有找到作品，可以换个关键词或图源试试。"
                }
                self.gridCollection.reloadData()
            } catch is CancellationError {
                return
            } catch let err as GalleryError {
                if err.status == 401 || err.status == 403 {
                    self.showBanner("访问图源需要先登录箱庭", showLoginButton: true)
                }
                self.emptyLabel.stringValue = err.message
                self.emptyLabel.isHidden = !self.displayedBooks.isEmpty
            } catch {
                self.emptyLabel.stringValue = "图源加载失败"
                self.emptyLabel.isHidden = !self.displayedBooks.isEmpty
            }
        }
    }

    private func tapHeroResume() {
        guard let recent = libraryStore.recentBooks().first else { return }
        openDetail(for: recent, autoResume: true)
    }

    private func tapHeroDetail() {
        guard let recent = libraryStore.recentBooks().first else { return }
        openDetail(for: recent, autoResume: false)
    }

    // MARK: - 作品详情与章节离线下载

    private func openDetail(for book: MangaBook, autoResume: Bool = false) {
        let resolved = libraryStore.book(id: book.id) ?? book
        activeDetailBook = resolved
        activeDetailChapters = []
        activeDetailReversed = false
        detailOverlay.isHidden = false
        updateDetailHeader(info: nil)
        loadDetail(for: resolved, autoResume: autoResume)
    }

    private func closeDetail() {
        detailTask?.cancel()
        detailOverlay.isHidden = true
        activeDetailBook = nil
        reloadGrid()
    }

    private func updateDetailHeader(info: MangaBookInfo?) {
        guard let book = activeDetailBook else { return }
        detailTitleLabel.stringValue = book.title
        var metaParts = [book.sourceLabel]
        if let pos = book.progress {
            metaParts.append(pos.displayText)
        }
        if let info, !info.subtitleText.isEmpty {
            metaParts.append(info.subtitleText)
        }
        detailMetaLabel.stringValue = metaParts.joined(separator: " · ")
        detailSynopsisLabel.stringValue = info?.description?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        detailSynopsisLabel.isHidden = detailSynopsisLabel.stringValue.isEmpty
        detailStartBtn.title = book.progress == nil ? "开始阅读" : "继续阅读"
        detailPinBtn.title = book.pinned ? "已收藏" : "收藏"
        detailPinBtn.symbol = book.pinned ? "heart.fill" : "heart"

        detailCoverTask?.cancel()
        let cacheID = "manga:cover:\(book.id)"
        if let cached = GalleryImages.shared.anyCached(cacheID) {
            detailCoverView.image = NSImage(cgImage: cached, size: NSSize(width: cached.width, height: cached.height))
        } else {
            detailCoverView.image = nil
            let path = api.coverPath(bookID: book.id)
            detailCoverTask = Task { @MainActor [weak self] in
                let cg = await GalleryImages.shared.load(path, cacheID: cacheID, maxPixel: 480)
                guard let self, let cg, !Task.isCancelled else { return }
                self.detailCoverView.image = NSImage(cgImage: cg, size: NSSize(width: cg.width, height: cg.height))
            }
        }
    }

    private func loadDetail(for book: MangaBook, autoResume: Bool = false) {
        detailTask?.cancel()
        detailStatusLabel.stringValue = "正在获取章节目录…"
        detailStatusLabel.isHidden = false
        detailChaptersStack.arrangedSubviews.forEach { $0.removeFromSuperview() }

        detailTask = Task { @MainActor [weak self] in
            guard let self else { return }
            async let infoFetch: MangaBookInfo? = try? self.api.fetchInfo(bookID: book.id)
            var chapters: [MangaChapter] = []
            var usingOfflineOnly = false
            do {
                chapters = try await self.api.fetchChapters(bookID: book.id)
            } catch is CancellationError {
                return
            } catch {
                let offlineEntries = self.offlineStore.entries(forBookID: book.id).filter(\.hasLocalPages)
                if !offlineEntries.isEmpty {
                    chapters = offlineEntries.map(\.chapter).sorted { $0.id < $1.id }
                    usingOfflineOnly = true
                } else {
                    let msg = (error as? GalleryError)?.message ?? "章节目录暂时无法加载"
                    self.detailStatusLabel.stringValue = msg
                    self.detailStatusLabel.isHidden = false
                    return
                }
            }
            let info = await infoFetch
            guard !Task.isCancelled else { return }

            self.activeDetailBook = self.libraryStore.book(id: book.id) ?? book
            self.activeDetailChapters = chapters
            self.updateDetailHeader(info: info)

            if chapters.isEmpty {
                self.detailStatusLabel.stringValue = "暂无可读章节"
                self.detailStatusLabel.isHidden = false
                return
            }

            if usingOfflineOnly {
                self.detailStatusLabel.stringValue = "当前离线 · 仅显示本机已下载的 \(chapters.count) 个章节"
                self.detailStatusLabel.isHidden = false
            } else {
                self.detailStatusLabel.isHidden = true
            }

            if let curID = self.activeDetailBook?.progress?.chapter.id,
               let cur = chapters.first(where: { $0.id == curID }) {
                self.activeDetailGroup = MangaChapterGroup.classify(cur).rawValue
            } else if let firstUnlocked = chapters.first(where: { !$0.locked }) {
                self.activeDetailGroup = MangaChapterGroup.classify(firstUnlocked).rawValue
            }
            self.renderDetailChapters()

            if autoResume {
                self.openResumeChapter()
            }
        }
    }

    private func groupedChapters() -> [(name: String, chapters: [MangaChapter])] {
        var result: [(String, [MangaChapter])] = []
        for group in MangaChapterGroup.allCases {
            let list = activeDetailChapters.filter { MangaChapterGroup.classify($0) == group }
            if !list.isEmpty { result.append((group.rawValue, list)) }
        }
        return result
    }

    private func renderDetailChapters() {
        guard let book = activeDetailBook else { return }
        let latestBook = libraryStore.book(id: book.id) ?? book
        activeDetailBook = latestBook
        detailPinBtn.title = latestBook.pinned ? "已收藏" : "收藏"
        detailPinBtn.symbol = latestBook.pinned ? "heart.fill" : "heart"
        detailStartBtn.title = latestBook.progress == nil ? "开始阅读" : "继续阅读"
        detailSortBtn.title = activeDetailReversed ? "正序" : "倒序"

        let groups = groupedChapters()
        let groupNames = groups.map(\.name) + ["书签"]
        if !groupNames.contains(activeDetailGroup), let first = groupNames.first {
            activeDetailGroup = first
        }

        detailGroupBar.arrangedSubviews.forEach { $0.removeFromSuperview() }
        for name in groupNames {
            let btn = BarButton(name) { [weak self] in
                self?.activeDetailGroup = name
                self?.renderDetailChapters()
            }
            btn.isOn = (name == activeDetailGroup)
            btn.translatesAutoresizingMaskIntoConstraints = false
            NSLayoutConstraint.activate([
                btn.heightAnchor.constraint(equalToConstant: BarButton.height),
                btn.widthAnchor.constraint(equalToConstant: btn.fittingWidth),
            ])
            detailGroupBar.addArrangedSubview(btn)
        }

        detailChaptersStack.arrangedSubviews.forEach { $0.removeFromSuperview() }

        if activeDetailGroup == "书签" {
            let marks = latestBook.sortedMarks
            if marks.isEmpty {
                let note = NSTextField(labelWithString: "阅读时按 B 或点书签图标，即可在这里快速回到那一页。")
                note.font = .systemFont(ofSize: 13)
                note.textColor = GalleryTheme.textSecondary
                detailChaptersStack.addArrangedSubview(note)
                return
            }
            for mark in marks {
                let btn = CapsuleActionButton(mark.displayText, symbol: "bookmark.fill", style: .secondary, height: 32, fontSize: 12.5) { [weak self] in
                    guard let self,
                          let ch = self.activeDetailChapters.first(where: { $0.id == mark.chapter.id && !$0.locked }) else { return }
                    self.openReader(book: latestBook, chapter: ch, page: mark.page)
                }
                detailChaptersStack.addArrangedSubview(btn)
            }
            return
        }

        var list = groups.first(where: { $0.name == activeDetailGroup })?.chapters ?? []
        if activeDetailReversed { list.reverse() }

        for chapter in list {
            let key = MangaOfflineEntry.makeKey(bookID: latestBook.id, chapterID: chapter.id)
            let offline = offlineStore.entry(forKey: key)
            let isDownloading = downloadManager.isDownloading(key: key)
            let isQueued = downloadManager.isQueued(key: key)
            let row = MangaChapterRowView()
            row.configure(
                chapter: chapter,
                isCurrent: latestBook.progress?.chapter.id == chapter.id,
                readProgress: latestBook.chapterPosition(chapter.id),
                offline: offline,
                isDownloading: isDownloading,
                isQueued: isQueued,
                onRead: { [weak self] in
                    self?.openReader(book: latestBook, chapter: chapter, page: nil)
                },
                onToggleDownload: { [weak self] in
                    self?.downloadManager.toggleDownload(book: latestBook.summary, chapter: chapter)
                },
                onDelete: { [weak self] in
                    try? self?.downloadManager.delete(key: key)
                }
            )
            detailChaptersStack.addArrangedSubview(row)
            row.widthAnchor.constraint(equalTo: detailChaptersStack.widthAnchor).isActive = true
        }
    }

    private func openResumeChapter() {
        guard let book = activeDetailBook else { return }
        if let curID = book.progress?.chapter.id,
           let chapter = activeDetailChapters.first(where: { $0.id == curID && !$0.locked }) {
            openReader(book: book, chapter: chapter, page: book.progress?.page)
            return
        }
        if let first = activeDetailChapters.first(where: { !$0.locked }) {
            openReader(book: book, chapter: first, page: 0)
        }
    }

    private func openReader(book: MangaBook, chapter: MangaChapter, page: Int?) {
        let group = MangaChapterGroup.classify(chapter)
        let series = activeDetailChapters.filter { MangaChapterGroup.classify($0) == group }
        let targetPage = page ?? libraryStore.resumePage(for: book, chapterID: chapter.id)
        readerView.isHidden = false
        readerView.open(book: book, series: series.isEmpty ? [chapter] : series, chapter: chapter, page: targetPage)
    }

    private func closeReader() {
        readerView.isHidden = true
        reloadVisibleUI()
    }

    private func tapDetailStartReading() { openResumeChapter() }

    private func tapDetailTogglePin() {
        guard let book = activeDetailBook else { return }
        activeDetailBook = libraryStore.togglePin(book: book)
        renderDetailChapters()
    }

    private func tapDetailRefreshChapters() {
        guard let book = activeDetailBook else { return }
        loadDetail(for: book)
    }

    private func tapDetailToggleSort() {
        activeDetailReversed.toggle()
        renderDetailChapters()
    }

    // MARK: - NSCollectionViewDataSource

    func collectionView(_ collectionView: NSCollectionView, numberOfItemsInSection section: Int) -> Int {
        displayedBooks.count
    }

    func collectionView(_ collectionView: NSCollectionView, itemForRepresentedObjectAt indexPath: IndexPath) -> NSCollectionViewItem {
        let item = collectionView.makeItem(withIdentifier: MangaCoverCollectionItem.reuseID, for: indexPath)
        guard let cell = item as? MangaCoverCollectionItem, indexPath.item < displayedBooks.count else {
            return item
        }
        let book = displayedBooks[indexPath.item]
        let summary = offlineStore.bookDownloadSummary(bookID: book.id)
        let activeForBook = downloadManager.activeKey?.hasPrefix("\(book.id)/") ?? false

        var badge: String?
        if activeForBook {
            badge = "下载中"
        } else if summary.completedChapters > 0 {
            badge = "离线 \(summary.completedChapters) 话"
        } else if summary.partialChapters > 0 {
            badge = "已存 \(summary.totalPages) 页"
        }

        cell.configure(
            book: book,
            coverPath: api.coverPath(bookID: book.id),
            offlineBadge: badge,
            isDownloading: activeForBook
        ) { [weak self] in
            self?.openDetail(for: book)
        }
        return cell
    }
}

private final class FlippedDetailClipView: NSView {
    override var isFlipped: Bool { true }
}

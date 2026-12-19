import AppKit

// 原生看图的 PinPix 风格统一详情页（全屏大图往下滚展开）：
// 画师行 + 关注 → 标题与可折叠简介 → 双语标签胶囊 → 作者的其他作品横条 → 多列无限相似作品瀑布流。
// 全程共用同一套 GalleryTheme（暖黑 / 暖纸）、GalleryImages（SDWebImage）与 TileView，无嵌套卡片壳。

@objc(HKDetailScrollView)
final class DetailScrollView: NSScrollView {
    var onPullDown: ((NSEvent, Bool) -> Void)?
    var onScrolled: (() -> Void)?
    private var pullingDown = false

    override init(frame: NSRect) {
        super.init(frame: frame)
        drawsBackground = false
        hasVerticalScroller = true
        hasHorizontalScroller = false
        scrollerStyle = .overlay
        autohidesScrollers = true
        automaticallyAdjustsContentInsets = false
        contentView.postsBoundsChangedNotifications = true
        NotificationCenter.default.addObserver(self, selector: #selector(handleBoundsChange), name: NSView.boundsDidChangeNotification, object: contentView)
    }
    required init?(coder: NSCoder) { fatalError() }
    deinit { NotificationCenter.default.removeObserver(self) }

    @objc private func handleBoundsChange() { onScrolled?() }

    override func scrollWheel(with event: NSEvent) {
        let atTop = documentVisibleRect.minY <= 1.0
        if event.phase == [] && event.momentumPhase == [] {
            if atTop, event.scrollingDeltaY > 0.5 {
                onPullDown?(event, true)
                return
            }
            super.scrollWheel(with: event)
            return
        }
        if event.momentumPhase != [] {
            if pullingDown {
                onPullDown?(event, false)
                pullingDown = false
                return
            }
            super.scrollWheel(with: event)
            return
        }
        if event.phase.contains(.began) { pullingDown = false }
        if !pullingDown, atTop, event.scrollingDeltaY > 0, abs(event.scrollingDeltaY) >= abs(event.scrollingDeltaX) * 1.1 {
            pullingDown = true
            onPullDown?(event, true)
            return
        }
        if pullingDown {
            onPullDown?(event, false)
            if event.phase.contains(.ended) || event.phase.contains(.cancelled) { pullingDown = false }
            return
        }
        super.scrollWheel(with: event)
    }
}

final class AuthorAvatarView: NSView {
    private let imageLayer = CALayer()
    private let initialLabel = NSTextField(labelWithString: "")
    private var task: Task<Void, Never>?
    private var currentURL = ""

    override init(frame: NSRect) {
        super.init(frame: frame)
        wantsLayer = true
        layer?.masksToBounds = true
        imageLayer.contentsGravity = .resizeAspectFill
        imageLayer.actions = ["contents": NSNull(), "bounds": NSNull(), "position": NSNull()]
        layer?.addSublayer(imageLayer)
        initialLabel.alignment = .center
        initialLabel.font = .systemFont(ofSize: 15, weight: .semibold)
        addSubview(initialLabel)
        applyTheme()
    }
    required init?(coder: NSCoder) { fatalError() }
    override var isFlipped: Bool { true }

    override func layout() {
        super.layout()
        layer?.cornerRadius = min(bounds.width, bounds.height) / 2
        imageLayer.frame = bounds
        initialLabel.sizeToFit()
        initialLabel.frame = NSRect(x: 0, y: (bounds.height - initialLabel.frame.height) / 2, width: bounds.width, height: initialLabel.frame.height)
    }

    func applyTheme() {
        layer?.backgroundColor = GalleryTheme.chipFill.cgColor
        initialLabel.textColor = GalleryTheme.textSecondary
    }

    func configure(url: String, name: String) {
        let initial = name.trimmingCharacters(in: .whitespacesAndNewlines).first.map { String($0).uppercased() } ?? "P"
        initialLabel.stringValue = initial
        needsLayout = true
        if url == currentURL, imageLayer.contents != nil { return }
        task?.cancel(); task = nil
        currentURL = url
        imageLayer.contents = nil
        initialLabel.isHidden = false
        guard !url.isEmpty else { return }
        if let hit = GalleryImages.shared.cached(url, maxPixel: 160) ?? GalleryImages.shared.anyCached(url) {
            imageLayer.contents = hit
            initialLabel.isHidden = true
            return
        }
        task = Task { @MainActor [weak self] in
            let img = await GalleryImages.shared.load(url, maxPixel: 160)
            guard let self, !Task.isCancelled, self.currentURL == url, let img else { return }
            self.imageLayer.contents = img
            self.initialLabel.isHidden = true
        }
    }

    func reset() {
        task?.cancel(); task = nil
        currentURL = ""
        imageLayer.contents = nil
        initialLabel.isHidden = false
    }
}

final class FollowPillButton: NSView {
    var followed = false { didSet { needsDisplay = true; setAccessibilityLabel(followed ? "已关注" : "关注") } }
    var pending = false { didSet { alphaValue = pending ? 0.58 : 1; needsDisplay = true } }
    var onClick: (() -> Void)?
    private var hovering = false
    private var pressed = false

    override init(frame: NSRect) {
        super.init(frame: frame)
        setAccessibilityRole(.button)
        setAccessibilityLabel("关注")
    }
    required init?(coder: NSCoder) { fatalError() }
    override var isFlipped: Bool { true }

    var fittingSizeValue: NSSize {
        let text = followed ? "已关注" : "关注"
        let w = (text as NSString).size(withAttributes: [.font: NSFont.systemFont(ofSize: 13, weight: .semibold)]).width
        return NSSize(width: max(76, ceil(w) + 32), height: 32)
    }

    override func updateTrackingAreas() {
        super.updateTrackingAreas()
        trackingAreas.forEach(removeTrackingArea)
        addTrackingArea(NSTrackingArea(rect: bounds, options: [.mouseEnteredAndExited, .activeInKeyWindow], owner: self))
    }
    override func mouseEntered(with event: NSEvent) { hovering = true; needsDisplay = true }
    override func mouseExited(with event: NSEvent) { hovering = false; pressed = false; needsDisplay = true }
    override func mouseDown(with event: NSEvent) { guard !pending else { return }; pressed = true; needsDisplay = true }
    override func mouseUp(with event: NSEvent) {
        let inside = bounds.contains(convert(event.locationInWindow, from: nil))
        pressed = false; needsDisplay = true
        if inside, !pending { onClick?() }
    }

    override func draw(_ dirtyRect: NSRect) {
        let r = bounds.height / 2
        let path = NSBezierPath(roundedRect: bounds.insetBy(dx: 0.5, dy: 0.5), xRadius: r, yRadius: r)
        if followed {
            (pressed ? GalleryTheme.pillPressedFill : (hovering ? GalleryTheme.chipHover : GalleryTheme.chipFill)).setFill()
            path.fill()
            GalleryTheme.chipBorder.setStroke()
            path.lineWidth = 0.75
            path.stroke()
        } else {
            let fill = GalleryTheme.primaryActionFill.withAlphaComponent(pressed ? 0.78 : (hovering ? 0.90 : 1.0))
            fill.setFill()
            path.fill()
        }
        let text = followed ? "已关注" : "关注"
        let color = followed ? GalleryTheme.textPrimary : GalleryTheme.primaryActionText
        let attr: [NSAttributedString.Key: Any] = [.font: NSFont.systemFont(ofSize: 13, weight: .semibold), .foregroundColor: color]
        let sz = (text as NSString).size(withAttributes: attr)
        (text as NSString).draw(at: NSPoint(x: (bounds.width - sz.width) / 2, y: (bounds.height - sz.height) / 2 - 0.5), withAttributes: attr)
    }
}

final class TagChipButton: NSView {
    let tagItem: GalleryTagItem
    var onClick: (() -> Void)?
    var onContext: ((NSEvent) -> Void)?
    private var hovering = false
    private var pressed = false

    init(_ tagItem: GalleryTagItem) {
        self.tagItem = tagItem
        super.init(frame: .zero)
        setAccessibilityRole(.button)
        setAccessibilityLabel(tagItem.displayText)
        toolTip = tagItem.translated.isEmpty ? "#\(tagItem.name)" : "#\(tagItem.name) · \(tagItem.translated)"
    }
    required init?(coder: NSCoder) { fatalError() }
    override var isFlipped: Bool { true }

    private var hasTrans: Bool {
        let t = tagItem.translated.trimmingCharacters(in: .whitespacesAndNewlines)
        return !t.isEmpty && t.caseInsensitiveCompare(tagItem.name) != .orderedSame
    }

    private func attributedLabel() -> NSMutableAttributedString {
        let attr = NSMutableAttributedString()
        attr.append(NSAttributedString(string: "#", attributes: [.font: NSFont.systemFont(ofSize: 12, weight: .medium), .foregroundColor: GalleryTheme.textMuted]))
        attr.append(NSAttributedString(string: " " + tagItem.name, attributes: [.font: NSFont.systemFont(ofSize: 12.5, weight: .medium), .foregroundColor: GalleryTheme.textPrimary]))
        if hasTrans {
            attr.append(NSAttributedString(string: " · " + tagItem.translated, attributes: [.font: NSFont.systemFont(ofSize: 12, weight: .regular), .foregroundColor: GalleryTheme.textSecondary]))
        }
        return attr
    }

    func fittingWidth(maxWidth: CGFloat) -> CGFloat {
        min(maxWidth, ceil(attributedLabel().size().width) + 26)
    }

    override func updateTrackingAreas() {
        super.updateTrackingAreas()
        trackingAreas.forEach(removeTrackingArea)
        addTrackingArea(NSTrackingArea(rect: bounds, options: [.mouseEnteredAndExited, .activeInKeyWindow], owner: self))
    }
    override func mouseEntered(with event: NSEvent) { hovering = true; needsDisplay = true }
    override func mouseExited(with event: NSEvent) { hovering = false; pressed = false; needsDisplay = true }
    override func mouseDown(with event: NSEvent) { pressed = true; needsDisplay = true }
    override func mouseUp(with event: NSEvent) {
        let inside = bounds.contains(convert(event.locationInWindow, from: nil))
        pressed = false; needsDisplay = true
        if inside { onClick?() }
    }
    override func rightMouseDown(with event: NSEvent) { onContext?(event) }

    override func draw(_ dirtyRect: NSRect) {
        let path = NSBezierPath(roundedRect: bounds.insetBy(dx: 0.5, dy: 0.5), xRadius: bounds.height / 2, yRadius: bounds.height / 2)
        (pressed ? GalleryTheme.pillPressedFill : (hovering ? GalleryTheme.chipHover : GalleryTheme.chipFill)).setFill()
        path.fill()
        GalleryTheme.chipBorder.setStroke()
        path.lineWidth = 0.5
        path.stroke()

        let attr = attributedLabel()
        let para = NSMutableParagraphStyle()
        para.lineBreakMode = .byTruncatingTail
        attr.addAttribute(.paragraphStyle, value: para, range: NSRange(location: 0, length: attr.length))
        let drawRect = NSRect(x: 12, y: (bounds.height - 16) / 2, width: max(0, bounds.width - 24), height: 17)
        attr.draw(in: drawRect)
    }
}

final class DetailLinkButton: NSView {
    var title: String { didSet { needsDisplay = true; setAccessibilityLabel(title) } }
    var onClick: (() -> Void)?
    private var hovering = false
    private var pressed = false

    init(_ title: String, onClick: (() -> Void)? = nil) {
        self.title = title
        self.onClick = onClick
        super.init(frame: .zero)
        setAccessibilityRole(.button)
        setAccessibilityLabel(title)
    }
    required init?(coder: NSCoder) { fatalError() }
    override var isFlipped: Bool { true }

    var fittingSizeValue: NSSize {
        let w = (title as NSString).size(withAttributes: [.font: NSFont.systemFont(ofSize: 12.5, weight: .medium)]).width
        return NSSize(width: ceil(w) + 16, height: 26)
    }

    override func updateTrackingAreas() {
        super.updateTrackingAreas()
        trackingAreas.forEach(removeTrackingArea)
        addTrackingArea(NSTrackingArea(rect: bounds, options: [.mouseEnteredAndExited, .activeInKeyWindow], owner: self))
    }
    override func mouseEntered(with event: NSEvent) { hovering = true; needsDisplay = true }
    override func mouseExited(with event: NSEvent) { hovering = false; pressed = false; needsDisplay = true }
    override func mouseDown(with event: NSEvent) { pressed = true; needsDisplay = true }
    override func mouseUp(with event: NSEvent) {
        let inside = bounds.contains(convert(event.locationInWindow, from: nil))
        pressed = false; needsDisplay = true
        if inside { onClick?() }
    }

    override func draw(_ dirtyRect: NSRect) {
        if pressed || hovering {
            let path = NSBezierPath(roundedRect: bounds, xRadius: bounds.height / 2, yRadius: bounds.height / 2)
            (pressed ? GalleryTheme.pillPressedFill : GalleryTheme.pillHoverFill).setFill()
            path.fill()
        }
        let color = hovering ? GalleryTheme.textPrimary : GalleryTheme.textSecondary
        let attr: [NSAttributedString.Key: Any] = [.font: NSFont.systemFont(ofSize: 12.5, weight: .medium), .foregroundColor: color]
        let sz = (title as NSString).size(withAttributes: attr)
        (title as NSString).draw(at: NSPoint(x: (bounds.width - sz.width) / 2, y: (bounds.height - sz.height) / 2 - 0.5), withAttributes: attr)
    }
}

@objc(HKAuthorWorksStrip)
final class AuthorWorksStrip: NSScrollView {
    private final class Doc: NSView {
        override var isFlipped: Bool { true }
        var onClick: ((Int) -> Void)?
        var onContext: ((Int, NSEvent) -> Void)?
        var frames: [NSRect] = []
        var tiles: [TileView] = []
        private var downIdx: Int?
        private var downPt = NSPoint.zero

        private func hit(_ e: NSEvent) -> Int? {
            let p = convert(e.locationInWindow, from: nil)
            return frames.firstIndex { $0.contains(p) }
        }
        override func mouseDown(with event: NSEvent) {
            downIdx = hit(event)
            downPt = event.locationInWindow
            if let i = downIdx, i < tiles.count { tiles[i].setPressed(true) }
        }
        override func mouseDragged(with event: NSEvent) {
            if hypot(event.locationInWindow.x - downPt.x, event.locationInWindow.y - downPt.y) > 6 {
                if let i = downIdx, i < tiles.count { tiles[i].setPressed(false) }
                downIdx = nil
            }
        }
        override func mouseUp(with event: NSEvent) {
            if let i = downIdx, i < tiles.count { tiles[i].setPressed(false) }
            if let i = downIdx, i == hit(event) { onClick?(i) }
            downIdx = nil
        }
        override func rightMouseDown(with event: NSEvent) {
            if let i = hit(event) { onContext?(i, event) }
        }
    }

    var onSelect: (([GalleryItem], Int) -> Void)?
    var onContext: ((GalleryItem, NSEvent) -> Void)?
    private let doc = Doc()
    private(set) var items: [GalleryItem] = []
    static let stripHeight: CGFloat = 136

    override init(frame: NSRect) {
        super.init(frame: frame)
        drawsBackground = false
        hasVerticalScroller = false
        hasHorizontalScroller = false
        verticalScrollElasticity = .none
        horizontalScrollElasticity = .allowed
        automaticallyAdjustsContentInsets = false
        documentView = doc
        doc.onClick = { [weak self] i in
            guard let self, i >= 0, i < self.items.count else { return }
            self.onSelect?(self.items, i)
        }
        doc.onContext = { [weak self] i, e in
            guard let self, i >= 0, i < self.items.count else { return }
            self.onContext?(self.items[i], e)
        }
    }
    required init?(coder: NSCoder) { fatalError() }

    override func scrollWheel(with event: NSEvent) {
        // 竖向滚轮/双指上下滚时让给外层详情页竖滚，不卡在横条里
        if abs(event.scrollingDeltaY) > abs(event.scrollingDeltaX) * 1.15 {
            nextResponder?.scrollWheel(with: event)
            return
        }
        super.scrollWheel(with: event)
    }

    func setItems(_ list: [GalleryItem], prefs: GalleryPrefs, scale: CGFloat) {
        items = list
        doc.tiles.forEach { $0.reset(); $0.removeFromSuperview() }
        doc.tiles = []
        doc.frames = []
        var x: CGFloat = 0
        let h = Self.stripHeight
        let gap: CGFloat = 6
        for it in list {
            let ratio = it.aspect > 0 ? (1 / it.aspect) : 0.85
            let w = round(min(188, max(92, h * ratio)))
            let f = NSRect(x: x, y: 0, width: w, height: h)
            let tv = TileView(frame: f)
            tv.layer?.cornerRadius = 10
            tv.configure(it, prefs: prefs, widthPt: w, scale: scale)
            doc.addSubview(tv)
            doc.tiles.append(tv)
            doc.frames.append(f)
            x += w + gap
        }
        doc.frame = NSRect(x: 0, y: 0, width: max(bounds.width, max(0, x - gap)), height: h)
        contentView.scroll(to: .zero)
        reflectScrolledClipView(contentView)
    }

    func syncFav(itemKey: String, faved: Bool, prefs: GalleryPrefs, scale: CGFloat) {
        for (i, var it) in items.enumerated() where it.key == itemKey {
            it.faved = faved
            items[i] = it
            if i < doc.tiles.count {
                doc.tiles[i].configure(it, prefs: prefs, widthPt: doc.frames[i].width, scale: scale)
            }
        }
    }

    func applyTheme() {
        doc.tiles.forEach { $0.applyTheme() }
    }
}

@objc(HKDetailMasonryView)
final class DetailMasonryView: NSView {
    var onSelect: (([GalleryItem], Int) -> Void)?
    var onContext: ((GalleryItem, NSEvent) -> Void)?
    private(set) var items: [GalleryItem] = []
    private var prefs = GalleryPrefs()
    private var frames: [NSRect] = []
    private var mounted: [Int: TileView] = [:]
    private var pool: [TileView] = []
    private var layoutWidth: CGFloat = 0
    private(set) var contentHeight: CGFloat = 0
    private var downIdx: Int?
    private var downPt = NSPoint.zero

    override init(frame: NSRect) {
        super.init(frame: frame)
        wantsLayer = true
    }
    required init?(coder: NSCoder) { fatalError() }
    override var isFlipped: Bool { true }

    func reset() {
        items = []
        frames = []
        contentHeight = 0
        for (_, tv) in mounted { tv.reset(); tv.removeFromSuperview(); pool.append(tv) }
        mounted.removeAll()
    }

    func setPrefs(_ p: GalleryPrefs) { prefs = p }

    func append(_ fresh: [GalleryItem], width: CGFloat) {
        guard !fresh.isEmpty else { return }
        items += fresh
        recomputeLayout(width: width)
    }

    @discardableResult
    func recomputeLayout(width: CGFloat) -> CGFloat {
        guard width > 40 else { contentHeight = 0; return 0 }
        layoutWidth = width
        let gap = GalleryTheme.gap
        let cols = min(6, max(2, Int((width / 225).rounded())))
        let colW = floor((width - gap * CGFloat(cols - 1)) / CGFloat(cols))
        var heights = [CGFloat](repeating: 0, count: cols)
        frames.removeAll(keepingCapacity: true)
        for it in items {
            var c = 0
            for i in 1..<cols where heights[i] < heights[c] - 0.5 { c = i }
            let h = round(colW * it.aspect)
            frames.append(NSRect(x: CGFloat(c) * (colW + gap), y: heights[c], width: colW, height: h))
            heights[c] += h + gap
        }
        contentHeight = max(0, (heights.max() ?? 0) - (items.isEmpty ? 0 : gap))
        for (i, tv) in mounted where i < frames.count { tv.frame = frames[i] }
        return contentHeight
    }

    func updateVisible(in visibleRectInSelf: NSRect, scale: CGFloat) {
        guard !frames.isEmpty else { return }
        let band = visibleRectInSelf.insetBy(dx: 0, dy: -520)
        var keep = Set<Int>()
        for (i, f) in frames.enumerated() where f.intersects(band) { keep.insert(i) }
        for (i, tv) in mounted where !keep.contains(i) {
            tv.reset()
            tv.removeFromSuperview()
            pool.append(tv)
            mounted.removeValue(forKey: i)
        }
        for i in keep where mounted[i] == nil {
            let tv = pool.popLast() ?? TileView(frame: frames[i])
            tv.frame = frames[i]
            tv.layer?.cornerRadius = GalleryTheme.tileRadius
            tv.configure(items[i], prefs: prefs, widthPt: frames[i].width, scale: scale)
            addSubview(tv)
            mounted[i] = tv
        }
    }

    func syncFav(itemKey: String, faved: Bool, scale: CGFloat) {
        for (i, var it) in items.enumerated() where it.key == itemKey {
            it.faved = faved
            items[i] = it
            if let tv = mounted[i], i < frames.count {
                tv.configure(it, prefs: prefs, widthPt: frames[i].width, scale: scale)
            }
        }
    }

    func applyTheme() {
        mounted.values.forEach { $0.applyTheme() }
    }

    private func hit(_ e: NSEvent) -> Int? {
        let p = convert(e.locationInWindow, from: nil)
        for (i, tv) in mounted where tv.frame.contains(p) { return i }
        return frames.firstIndex { $0.contains(p) }
    }
    override func mouseDown(with event: NSEvent) {
        downIdx = hit(event)
        downPt = event.locationInWindow
        if let i = downIdx { mounted[i]?.setPressed(true) }
    }
    override func mouseDragged(with event: NSEvent) {
        if hypot(event.locationInWindow.x - downPt.x, event.locationInWindow.y - downPt.y) > 6 {
            if let i = downIdx { mounted[i]?.setPressed(false) }
            downIdx = nil
        }
    }
    override func mouseUp(with event: NSEvent) {
        if let i = downIdx { mounted[i]?.setPressed(false) }
        if let i = downIdx, i == hit(event), i < items.count { onSelect?(items, i) }
        downIdx = nil
    }
    override func rightMouseDown(with event: NSEvent) {
        if let i = hit(event), i < items.count { onContext?(items[i], event) }
    }
}

private final class AuthorIdentityButton: NSView {
    let avatar = AuthorAvatarView()
    let nameLabel = NSTextField(labelWithString: "")
    let subLabel = NSTextField(labelWithString: "")
    var enabledClick = false
    var onClick: (() -> Void)?
    private var hovering = false

    override init(frame: NSRect) {
        super.init(frame: frame)
        wantsLayer = true
        layer?.cornerRadius = 12
        layer?.cornerCurve = .continuous
        addSubview(avatar)
        nameLabel.font = .systemFont(ofSize: 15, weight: .semibold)
        nameLabel.lineBreakMode = .byTruncatingTail
        nameLabel.maximumNumberOfLines = 1
        addSubview(nameLabel)
        subLabel.font = .systemFont(ofSize: 12, weight: .regular)
        subLabel.lineBreakMode = .byTruncatingTail
        subLabel.maximumNumberOfLines = 1
        addSubview(subLabel)
        applyTheme()
    }
    required init?(coder: NSCoder) { fatalError() }
    override var isFlipped: Bool { true }

    override func updateTrackingAreas() {
        super.updateTrackingAreas()
        trackingAreas.forEach(removeTrackingArea)
        addTrackingArea(NSTrackingArea(rect: bounds, options: [.mouseEnteredAndExited, .activeInKeyWindow], owner: self))
    }
    override func mouseEntered(with event: NSEvent) {
        guard enabledClick else { return }
        hovering = true
        layer?.backgroundColor = GalleryTheme.pillHoverFill.cgColor
    }
    override func mouseExited(with event: NSEvent) {
        hovering = false
        layer?.backgroundColor = NSColor.clear.cgColor
    }
    override func mouseUp(with event: NSEvent) {
        guard enabledClick, bounds.contains(convert(event.locationInWindow, from: nil)) else { return }
        onClick?()
    }

    override func layout() {
        super.layout()
        avatar.frame = NSRect(x: 4, y: (bounds.height - 40) / 2, width: 40, height: 40)
        let tx: CGFloat = 54
        let tw = max(0, bounds.width - tx - 10)
        nameLabel.sizeToFit()
        subLabel.sizeToFit()
        if subLabel.stringValue.isEmpty {
            nameLabel.frame = NSRect(x: tx, y: (bounds.height - nameLabel.frame.height) / 2, width: tw, height: nameLabel.frame.height)
            subLabel.isHidden = true
        } else {
            subLabel.isHidden = false
            let nh = nameLabel.frame.height, sh = subLabel.frame.height
            let top = (bounds.height - (nh + sh + 2)) / 2
            nameLabel.frame = NSRect(x: tx, y: top, width: tw, height: nh)
            subLabel.frame = NSRect(x: tx, y: top + nh + 2, width: tw, height: sh)
        }
    }

    func applyTheme() {
        avatar.applyTheme()
        nameLabel.textColor = GalleryTheme.textPrimary
        subLabel.textColor = GalleryTheme.textSecondary
        if hovering { layer?.backgroundColor = GalleryTheme.pillHoverFill.cgColor }
    }
}

@objc(HKGalleryDetailSheet)
final class GalleryDetailSheet: NSView {
    private final class Doc: NSView { override var isFlipped: Bool { true } }

    var onPullDown: ((NSEvent, Bool) -> Void)?
    var onDismissTap: (() -> Void)?
    var onSearchTag: ((String, String, Bool) -> Void)?         // (tag, source, exact)
    var onCopyTag: ((String) -> Void)?
    var onMuteTag: ((String) -> Void)?
    var onOpenAuthor: ((String, String, String, Bool) -> Void)? // (id, name, avatar, followed)
    var onToggleFollow: ((String, String, Bool, @escaping (Bool) -> Void) -> Void)?
    var onOpenRelatedInGrid: ((GalleryItem) -> Void)?
    var onDrill: (([GalleryItem], Int) -> Void)?
    var onContextItem: ((GalleryItem, NSEvent) -> Void)?

    private let backdropFx = NSVisualEffectView()
    private let grabberBar = NSView()
    private let grabberPill = NSView()
    private let drawerHeaderTitle = NSTextField(labelWithString: "作品详情")
    private lazy var drawerCloseBtn = BarButton("关闭", symbol: "xmark") { [weak self] in self?.onDismissTap?() }
    var isSideDrawer = false {
        didSet {
            guard oldValue != isSideDrawer else { return }
            updateDrawerChrome()
        }
    }
    private let scroll = DetailScrollView(frame: .zero)
    private let doc = Doc()

    private let authorRow = NSView()
    private let authorIdentity = AuthorIdentityButton()
    private let followButton = FollowPillButton()

    private let titleLabel = NSTextField(wrappingLabelWithString: "")
    private let metaLabel = NSTextField(labelWithString: "")
    private let captionLabel = NSTextField(wrappingLabelWithString: "")
    private let captionToggle = DetailLinkButton("展开简介")
    private let tagsContainer = NSView()
    private var tagButtons: [TagChipButton] = []
    private let divider1 = NSView()

    private let authorStripTitle = NSTextField(labelWithString: "作者的其他作品")
    private let authorStripAllBtn = DetailLinkButton("查看全部 ›")
    private let authorStrip = AuthorWorksStrip(frame: .zero)
    private let divider2 = NSView()

    private let relatedTitle = NSTextField(labelWithString: "更多相似作品")
    private let relatedGridBtn = DetailLinkButton("在网格里看全部 ›")
    private let relatedGrid = DetailMasonryView(frame: .zero)
    private let relatedStatus = NSTextField(labelWithString: "")
    private let relatedRetry = DetailLinkButton("重试相似作品")
    private let relatedSpinner = NSProgressIndicator()

    private(set) var currentItem: GalleryItem?
    private var prefs = GalleryPrefs()
    private var authorDetail: GalleryAuthorInfo?
    private var captionExpanded = false
    private var captionFullHeight: CGFloat = 0
    private var relatedSectionY: CGFloat = 0
    private var pendingScrollToRelated = false
    private var gen = 0
    private var relatedNext = ""
    private var relatedExhausted = false
    private var relatedLoading = false
    private var relatedEmptyPages = 0
    private var relatedSeen = Set<String>()
    private var relatedError = ""
    private var lastLayoutWidth: CGFloat = 0

    override init(frame: NSRect) {
        super.init(frame: frame)
        wantsLayer = true
        layer?.masksToBounds = true
        layer?.cornerRadius = 24
        layer?.cornerCurve = .continuous
        layer?.maskedCorners = [.layerMinXMinYCorner, .layerMaxXMinYCorner]
        layer?.borderWidth = 0.5

        backdropFx.blendingMode = .withinWindow
        backdropFx.state = .active
        backdropFx.isHidden = true
        addSubview(backdropFx)

        grabberBar.wantsLayer = true
        let clickGrab = NSClickGestureRecognizer(target: self, action: #selector(handleGrabberTap))
        grabberBar.addGestureRecognizer(clickGrab)
        addSubview(grabberBar)
        grabberPill.wantsLayer = true
        grabberPill.layer?.cornerRadius = 2
        grabberBar.addSubview(grabberPill)

        drawerHeaderTitle.font = .systemFont(ofSize: 13.5, weight: .semibold)
        drawerHeaderTitle.isHidden = true
        addSubview(drawerHeaderTitle)
        drawerCloseBtn.isHidden = true
        addSubview(drawerCloseBtn)

        scroll.documentView = doc
        scroll.onPullDown = { [weak self] e, began in self?.onPullDown?(e, began) }
        scroll.onScrolled = { [weak self] in self?.handleScroll() }
        addSubview(scroll)

        authorRow.wantsLayer = false
        authorIdentity.onClick = { [weak self] in
            guard let self, let it = self.currentItem, it.source == "pixiv", !it.authorID.isEmpty else { return }
            let name = self.authorDetail?.name.isEmpty == false ? self.authorDetail!.name : it.author
            let avatar = self.authorDetail?.avatar.isEmpty == false ? self.authorDetail!.avatar : it.authorAvatar
            let followed = self.authorDetail?.followed ?? it.authorFollowed
            self.onOpenAuthor?(it.authorID, name, avatar, followed)
        }
        authorRow.addSubview(authorIdentity)
        followButton.onClick = { [weak self] in self?.handleFollowClick() }
        authorRow.addSubview(followButton)
        doc.addSubview(authorRow)

        titleLabel.font = .systemFont(ofSize: 19, weight: .semibold)
        titleLabel.maximumNumberOfLines = 3
        titleLabel.lineBreakMode = .byTruncatingTail
        titleLabel.isSelectable = true
        doc.addSubview(titleLabel)

        metaLabel.font = .systemFont(ofSize: 12.5, weight: .regular)
        metaLabel.lineBreakMode = .byTruncatingTail
        doc.addSubview(metaLabel)

        captionLabel.font = .systemFont(ofSize: 13.5, weight: .regular)
        captionLabel.lineBreakMode = .byTruncatingTail
        captionLabel.isSelectable = true
        doc.addSubview(captionLabel)

        captionToggle.onClick = { [weak self] in
            guard let self else { return }
            self.captionExpanded.toggle()
            self.captionToggle.title = self.captionExpanded ? "收起" : "展开简介"
            self.relayoutDocument()
        }
        doc.addSubview(captionToggle)

        doc.addSubview(tagsContainer)
        divider1.wantsLayer = true
        doc.addSubview(divider1)

        authorStripTitle.font = .systemFont(ofSize: 14, weight: .semibold)
        doc.addSubview(authorStripTitle)
        authorStripAllBtn.onClick = { [weak self] in
            guard let self, let it = self.currentItem, it.source == "pixiv", !it.authorID.isEmpty else { return }
            let name = self.authorDetail?.name.isEmpty == false ? self.authorDetail!.name : it.author
            let avatar = self.authorDetail?.avatar.isEmpty == false ? self.authorDetail!.avatar : it.authorAvatar
            let followed = self.authorDetail?.followed ?? it.authorFollowed
            self.onOpenAuthor?(it.authorID, name, avatar, followed)
        }
        doc.addSubview(authorStripAllBtn)
        authorStrip.onSelect = { [weak self] list, idx in self?.onDrill?(list, idx) }
        authorStrip.onContext = { [weak self] it, e in self?.onContextItem?(it, e) }
        doc.addSubview(authorStrip)

        divider2.wantsLayer = true
        doc.addSubview(divider2)

        relatedTitle.font = .systemFont(ofSize: 14, weight: .semibold)
        doc.addSubview(relatedTitle)
        relatedGridBtn.onClick = { [weak self] in
            guard let self, let it = self.currentItem else { return }
            self.onOpenRelatedInGrid?(it)
        }
        doc.addSubview(relatedGridBtn)
        relatedGrid.onSelect = { [weak self] list, idx in self?.onDrill?(list, idx) }
        relatedGrid.onContext = { [weak self] it, e in self?.onContextItem?(it, e) }
        doc.addSubview(relatedGrid)

        relatedStatus.font = .systemFont(ofSize: 13, weight: .regular)
        relatedStatus.alignment = .center
        doc.addSubview(relatedStatus)
        relatedRetry.onClick = { [weak self] in self?.retryRelated() }
        relatedRetry.isHidden = true
        doc.addSubview(relatedRetry)
        relatedSpinner.style = .spinning
        relatedSpinner.controlSize = .small
        relatedSpinner.isDisplayedWhenStopped = false
        doc.addSubview(relatedSpinner)

        applyTheme()
    }
    required init?(coder: NSCoder) { fatalError() }
    override var isFlipped: Bool { true }
    override func mouseDown(with event: NSEvent) {}
    override func mouseUp(with event: NSEvent) {}
    private var scale: CGFloat { window?.backingScaleFactor ?? 2 }

    @objc private func handleGrabberTap() { onDismissTap?() }

    var scrollY: CGFloat { scroll.documentVisibleRect.minY }
    func setScrollY(_ y: CGFloat, animated: Bool = false) {
        let maxY = max(0, doc.frame.height - scroll.contentView.bounds.height)
        let target = NSPoint(x: 0, y: min(maxY, max(0, y)))
        if animated {
            NSAnimationContext.runAnimationGroup { ctx in
                ctx.duration = GalleryMotion.move
                ctx.timingFunction = GalleryMotion.ease
                scroll.contentView.animator().setBoundsOrigin(target)
            }
        } else {
            scroll.contentView.setBoundsOrigin(target)
        }
        scroll.reflectScrolledClipView(scroll.contentView)
        updateRelatedVisible()
    }

    func scrollToRelatedSection(animated: Bool = true) {
        guard relatedSectionY > 0 else { pendingScrollToRelated = true; return }
        pendingScrollToRelated = false
        setScrollY(max(0, relatedSectionY - 12), animated: animated)
    }

    private func updateDrawerChrome() {
        backdropFx.isHidden = !isSideDrawer
        grabberBar.isHidden = isSideDrawer
        drawerHeaderTitle.isHidden = !isSideDrawer
        drawerCloseBtn.isHidden = !isSideDrawer
        if isSideDrawer {
            layer?.cornerRadius = 20
            layer?.maskedCorners = [.layerMinXMinYCorner, .layerMinXMaxYCorner]
        } else {
            layer?.cornerRadius = 24
            layer?.maskedCorners = [.layerMinXMinYCorner, .layerMaxXMinYCorner]
        }
        applyTheme()
        lastLayoutWidth = 0
        needsLayout = true
    }

    func applyTheme() {
        backdropFx.material = GalleryTheme.glassMaterial
        backdropFx.appearance = GalleryTheme.appearance
        layer?.backgroundColor = (isSideDrawer ? GalleryTheme.detailSurface.withAlphaComponent(GalleryTheme.isLight ? 0.86 : 0.80) : GalleryTheme.detailSurface).cgColor
        layer?.borderColor = GalleryTheme.detailDivider.cgColor
        grabberPill.layer?.backgroundColor = GalleryTheme.textMuted.withAlphaComponent(0.35).cgColor
        drawerHeaderTitle.textColor = GalleryTheme.textPrimary
        drawerCloseBtn.needsDisplay = true
        scroll.appearance = GalleryTheme.appearance
        relatedSpinner.appearance = GalleryTheme.appearance
        authorIdentity.applyTheme()
        followButton.needsDisplay = true
        titleLabel.textColor = GalleryTheme.textPrimary
        metaLabel.textColor = GalleryTheme.textSecondary
        captionLabel.textColor = GalleryTheme.textSecondary
        captionToggle.needsDisplay = true
        tagButtons.forEach { $0.needsDisplay = true }
        divider1.layer?.backgroundColor = GalleryTheme.detailDivider.cgColor
        divider2.layer?.backgroundColor = GalleryTheme.detailDivider.cgColor
        authorStripTitle.textColor = GalleryTheme.textPrimary
        authorStripAllBtn.needsDisplay = true
        authorStrip.applyTheme()
        relatedTitle.textColor = GalleryTheme.textPrimary
        relatedGridBtn.needsDisplay = true
        relatedGrid.applyTheme()
        relatedStatus.textColor = GalleryTheme.textSecondary
        relatedRetry.needsDisplay = true
    }

    override func layout() {
        super.layout()
        backdropFx.frame = bounds
        if isSideDrawer {
            let headH: CGFloat = 46
            drawerHeaderTitle.sizeToFit()
            drawerHeaderTitle.frame = NSRect(x: 20, y: (headH - drawerHeaderTitle.frame.height) / 2, width: max(80, bounds.width - 68), height: drawerHeaderTitle.frame.height)
            drawerCloseBtn.frame = NSRect(x: bounds.width - 14 - 32, y: (headH - BarButton.height) / 2, width: 32, height: BarButton.height)
            scroll.frame = NSRect(x: 0, y: headH, width: bounds.width, height: max(0, bounds.height - headH))
        } else {
            let grabH: CGFloat = 22
            grabberBar.frame = NSRect(x: 0, y: 0, width: bounds.width, height: grabH)
            grabberPill.frame = NSRect(x: (bounds.width - 38) / 2, y: 9, width: 38, height: 4)
            scroll.frame = NSRect(x: 0, y: grabH, width: bounds.width, height: max(0, bounds.height - grabH))
        }
        if abs(bounds.width - lastLayoutWidth) > 0.5 {
            lastLayoutWidth = bounds.width
            relayoutDocument()
        } else {
            updateRelatedVisible()
        }
    }

    private func relayoutDocument() {
        let W = max(280, scroll.bounds.width)
        let innerMax: CGFloat = 1040
        let gridMax: CGFloat = 1360
        let padX: CGFloat = isSideDrawer ? 20 : 24
        let innerW = min(innerMax, W - padX * 2)
        let innerX = floor((W - innerW) / 2)
        let gridW = min(gridMax, W - (isSideDrawer ? 36 : 32))
        let gridX = floor((W - gridW) / 2)
        var y: CGFloat = 6

        if let it = currentItem, !it.author.isEmpty || (it.source == "pixiv" && !it.authorID.isEmpty) {
            authorRow.isHidden = false
            let rowH: CGFloat = 52
            authorRow.frame = NSRect(x: innerX, y: y, width: innerW, height: rowH)
            let showFollow = it.source == "pixiv" && !it.authorID.isEmpty
            followButton.isHidden = !showFollow
            let fsz = followButton.fittingSizeValue
            let rightW: CGFloat = showFollow ? fsz.width + 12 : 0
            authorIdentity.frame = NSRect(x: -4, y: 0, width: max(120, innerW - rightW + 4), height: rowH)
            followButton.frame = NSRect(x: innerW - fsz.width, y: (rowH - fsz.height) / 2, width: fsz.width, height: fsz.height)
            y += rowH + 14
        } else {
            authorRow.isHidden = true
        }

        titleLabel.frame = NSRect(x: innerX, y: y, width: innerW, height: 1000)
        let titleH = ceil(titleLabel.sizeThatFits(NSSize(width: innerW, height: 120)).height)
        titleLabel.frame = NSRect(x: innerX, y: y, width: innerW, height: max(22, titleH))
        y += titleLabel.frame.height + 6

        metaLabel.sizeToFit()
        metaLabel.frame = NSRect(x: innerX, y: y, width: innerW, height: max(16, ceil(metaLabel.frame.height)))
        y += metaLabel.frame.height + 10

        let hasCaption = !captionLabel.stringValue.isEmpty
        captionLabel.isHidden = !hasCaption
        if hasCaption {
            captionLabel.maximumNumberOfLines = 0
            captionFullHeight = ceil(captionLabel.sizeThatFits(NSSize(width: innerW, height: 2400)).height)
            let collapsedCap: CGFloat = 62
            let collapsible = captionFullHeight > collapsedCap + 10
            let showH = (!collapsible || captionExpanded) ? captionFullHeight : collapsedCap
            captionLabel.maximumNumberOfLines = (!collapsible || captionExpanded) ? 0 : 3
            captionLabel.frame = NSRect(x: innerX, y: y, width: innerW, height: showH)
            y += showH + 4
            captionToggle.isHidden = !collapsible
            if collapsible {
                let tsz = captionToggle.fittingSizeValue
                captionToggle.frame = NSRect(x: innerX - 8, y: y, width: tsz.width, height: tsz.height)
                y += tsz.height + 8
            } else {
                y += 6
            }
        } else {
            captionToggle.isHidden = true
        }

        if !tagButtons.isEmpty {
            tagsContainer.isHidden = false
            var tx: CGFloat = 0, ty: CGFloat = 0
            let chipH: CGFloat = 28, gapX: CGFloat = 6, gapY: CGFloat = 6
            for b in tagButtons {
                let bw = b.fittingWidth(maxWidth: innerW)
                if tx > 0, tx + bw > innerW { tx = 0; ty += chipH + gapY }
                b.frame = NSRect(x: tx, y: ty, width: bw, height: chipH)
                tx += bw + gapX
            }
            let tagsH = ty + chipH
            tagsContainer.frame = NSRect(x: innerX, y: y, width: innerW, height: tagsH)
            y += tagsH + 18
        } else {
            tagsContainer.isHidden = true
        }

        let showAuthorStrip = !authorStrip.items.isEmpty
        divider1.isHidden = !showAuthorStrip
        authorStripTitle.isHidden = !showAuthorStrip
        authorStripAllBtn.isHidden = !showAuthorStrip
        authorStrip.isHidden = !showAuthorStrip
        if showAuthorStrip {
            divider1.frame = NSRect(x: innerX, y: y, width: innerW, height: 0.5)
            y += 18
            authorStripTitle.sizeToFit()
            authorStripTitle.frame = NSRect(x: innerX, y: y + 2, width: authorStripTitle.frame.width, height: authorStripTitle.frame.height)
            let asz = authorStripAllBtn.fittingSizeValue
            authorStripAllBtn.frame = NSRect(x: innerX + innerW - asz.width + 6, y: y - 2, width: asz.width, height: asz.height)
            y += max(authorStripTitle.frame.height, asz.height) + 10
            authorStrip.frame = NSRect(x: innerX, y: y, width: innerW, height: AuthorWorksStrip.stripHeight)
            y += AuthorWorksStrip.stripHeight + 20
        }

        let showRelated = currentItem?.isRemote ?? false
        divider2.isHidden = !showRelated
        relatedTitle.isHidden = !showRelated
        relatedGridBtn.isHidden = !showRelated
        relatedGrid.isHidden = !showRelated
        relatedStatus.isHidden = !showRelated
        if showRelated {
            divider2.frame = NSRect(x: gridX, y: y, width: gridW, height: 0.5)
            y += 18
            relatedSectionY = y
            relatedTitle.sizeToFit()
            relatedTitle.frame = NSRect(x: gridX, y: y + 2, width: relatedTitle.frame.width, height: relatedTitle.frame.height)
            let rsz = relatedGridBtn.fittingSizeValue
            relatedGridBtn.frame = NSRect(x: gridX + gridW - rsz.width + 6, y: y - 2, width: rsz.width, height: rsz.height)
            y += max(relatedTitle.frame.height, rsz.height) + 12

            let gh = relatedGrid.recomputeLayout(width: gridW)
            relatedGrid.frame = NSRect(x: gridX, y: y, width: gridW, height: gh)
            y += gh + 14

            let statusText = relatedStatusText()
            relatedStatus.stringValue = statusText
            relatedStatus.isHidden = statusText.isEmpty
            if !statusText.isEmpty {
                relatedStatus.frame = NSRect(x: gridX, y: y, width: gridW, height: 20)
                y += 24
            }
            relatedRetry.isHidden = relatedError.isEmpty
            if !relatedError.isEmpty {
                let rbs = relatedRetry.fittingSizeValue
                relatedRetry.frame = NSRect(x: (W - rbs.width) / 2, y: y, width: rbs.width, height: rbs.height)
                y += rbs.height + 12
            }
            relatedSpinner.frame = NSRect(x: (W - 16) / 2, y: y, width: 16, height: 16)
            if relatedLoading { relatedSpinner.startAnimation(nil); y += 26 } else { relatedSpinner.stopAnimation(nil) }
        } else {
            relatedSectionY = 0
            relatedRetry.isHidden = true
            relatedSpinner.stopAnimation(nil)
        }

        doc.frame = NSRect(x: 0, y: 0, width: W, height: max(scroll.bounds.height + 1, y + 36))
        updateRelatedVisible()
        if pendingScrollToRelated, relatedSectionY > 0 {
            scrollToRelatedSection(animated: false)
        }
    }

    private func relatedStatusText() -> String {
        if !relatedError.isEmpty { return relatedError }
        if relatedLoading && relatedGrid.items.isEmpty { return "正在找相似作品…" }
        if relatedExhausted { return relatedGrid.items.isEmpty ? "没有找到相似作品" : "已经到底了" }
        return ""
    }

    private func updateRelatedVisible() {
        guard !relatedGrid.isHidden, !relatedGrid.items.isEmpty else { return }
        let visInDoc = scroll.documentVisibleRect
        let visInGrid = relatedGrid.convert(visInDoc, from: doc)
        relatedGrid.updateVisible(in: visInGrid, scale: scale)
    }

    private func handleScroll() {
        updateRelatedVisible()
        guard currentItem?.isRemote == true, !relatedLoading, !relatedExhausted, relatedError.isEmpty else { return }
        let vis = scroll.documentVisibleRect
        if doc.frame.height - vis.maxY < max(520, vis.height * 1.4) {
            loadMoreRelated()
        }
    }

    // MARK: 数据加载

    func reset() {
        gen += 1
        currentItem = nil
        authorDetail = nil
        authorIdentity.avatar.reset()
        authorStrip.setItems([], prefs: prefs, scale: scale)
        relatedGrid.reset()
        relatedLoading = false
        relatedExhausted = false
        relatedNext = ""
        relatedSeen.removeAll()
        relatedError = ""
        relatedSpinner.stopAnimation(nil)
    }

    func show(item: GalleryItem, prefs: GalleryPrefs, scrollToRelated: Bool = false) {
        self.prefs = prefs
        relatedGrid.setPrefs(prefs)
        let sameItem = currentItem?.key == item.key
        currentItem = item
        if sameItem {
            followButton.followed = authorDetail?.followed ?? item.authorFollowed
            if scrollToRelated { scrollToRelatedSection(animated: true) }
            return
        }

        gen += 1
        let g = gen
        authorDetail = nil
        captionExpanded = false
        captionToggle.title = "展开简介"
        pendingScrollToRelated = scrollToRelated
        relatedNext = ""
        relatedExhausted = false
        relatedLoading = false
        relatedEmptyPages = 0
        relatedSeen = [item.key]
        relatedError = ""
        relatedGrid.reset()
        authorStrip.setItems([], prefs: prefs, scale: scale)

        authorIdentity.enabledClick = (item.source == "pixiv" && !item.authorID.isEmpty)
        authorIdentity.nameLabel.stringValue = item.author.isEmpty ? (item.source == "mine" ? "我的图" : "未知画师") : item.author
        authorIdentity.subLabel.stringValue = (item.source == "pixiv" && !item.authorID.isEmpty) ? "查看画师全部作品" : ""
        authorIdentity.avatar.configure(url: item.authorAvatar, name: item.author)
        followButton.followed = item.authorFollowed
        followButton.pending = false

        titleLabel.stringValue = item.title.isEmpty ? (item.source == "mine" ? "我的图" : "无题") : item.title
        var facts: [String] = []
        facts.append(item.isRemote ? item.source : item.mineSourceLabel)
        if item.w > 0, item.h > 0 { facts.append("\(Int(item.w)) × \(Int(item.h))") }
        if item.pageCount > 1 { facts.append("\(item.pageCount) 张") }
        if !item.createDate.isEmpty { facts.append(String(item.createDate.prefix(10))) }
        if item.ai { facts.append("AI 生成") }
        metaLabel.stringValue = facts.joined(separator: " · ")

        captionLabel.stringValue = item.caption.trimmingCharacters(in: .whitespacesAndNewlines)

        tagButtons.forEach { $0.removeFromSuperview() }
        tagButtons = []
        for t in item.effectiveTagItems {
            let chip = TagChipButton(t)
            chip.onClick = { [weak self] in
                guard let self, let cur = self.currentItem else { return }
                self.onSearchTag?(t.name, cur.source, true)
            }
            chip.onContext = { [weak self, weak chip] e in
                guard let self, let chip else { return }
                self.showTagContextMenu(t, event: e, view: chip)
            }
            tagsContainer.addSubview(chip)
            tagButtons.append(chip)
        }

        scroll.contentView.scroll(to: .zero)
        scroll.reflectScrolledClipView(scroll.contentView)
        relayoutDocument()

        if item.source == "pixiv", !item.authorID.isEmpty {
            loadAuthorDetail(authorID: item.authorID, gen: g)
            loadAuthorWorks(authorID: item.authorID, currentKey: item.key, gen: g)
        }
        if item.isRemote {
            loadMoreRelated(gen: g)
        }
    }

    private func showTagContextMenu(_ tag: GalleryTagItem, event: NSEvent, view: NSView) {
        guard let cur = currentItem else { return }
        let menu = NSMenu()
        menu.autoenablesItems = false
        menu.addNote(tag.displayText)
        menu.addItem(.separator())
        menu.add("精确搜「\(tag.name)」") { [weak self] in self?.onSearchTag?(tag.name, cur.source, true) }
        if cur.source == "pixiv" {
            menu.add("模糊搜「\(tag.name)」") { [weak self] in self?.onSearchTag?(tag.name, cur.source, false) }
        }
        menu.add("拷贝标签") { [weak self] in self?.onCopyTag?(tag.name) }
        if cur.isRemote {
            menu.addItem(.separator())
            menu.add("屏蔽标签「\(tag.name)」") { [weak self] in self?.onMuteTag?(tag.name) }
        }
        NSMenu.popUpContextMenu(menu, with: event, for: view)
    }

    private func handleFollowClick() {
        guard let it = currentItem, it.source == "pixiv", !it.authorID.isEmpty, !followButton.pending else { return }
        followButton.pending = true
        let name = authorDetail?.name.isEmpty == false ? authorDetail!.name : it.author
        let wasFollowed = followButton.followed
        onToggleFollow?(it.authorID, name, wasFollowed) { [weak self] nowFollowed in
            guard let self else { return }
            self.followButton.pending = false
            self.followButton.followed = nowFollowed
            if self.currentItem?.authorID == it.authorID { self.currentItem?.authorFollowed = nowFollowed }
            if self.authorDetail?.id == it.authorID { self.authorDetail?.followed = nowFollowed }
            self.relayoutDocument()
        }
    }

    func syncFollow(authorID: String, followed: Bool) {
        guard currentItem?.authorID == authorID else { return }
        currentItem?.authorFollowed = followed
        if authorDetail?.id == authorID { authorDetail?.followed = followed }
        followButton.followed = followed
        relayoutDocument()
    }

    func syncFav(itemKey: String, faved: Bool) {
        if currentItem?.key == itemKey { currentItem?.faved = faved }
        authorStrip.syncFav(itemKey: itemKey, faved: faved, prefs: prefs, scale: scale)
        relatedGrid.syncFav(itemKey: itemKey, faved: faved, scale: scale)
    }

    private func loadAuthorDetail(authorID: String, gen g: Int) {
        let path = "/api/gallery/author?" + GalleryAPI.qs([("id", authorID)])
        Task { @MainActor [weak self] in
            guard let out = try? await GalleryAPI.shared.json(path),
                  let self, self.gen == g,
                  let raw = out["author"] as? [String: Any],
                  let info = GalleryAuthorInfo(dict: raw) else { return }
            self.authorDetail = info
            if !info.name.isEmpty { self.authorIdentity.nameLabel.stringValue = info.name }
            if !info.avatar.isEmpty { self.authorIdentity.avatar.configure(url: info.avatar, name: info.name) }
            var parts: [String] = []
            if info.totalIllusts > 0 { parts.append("\(info.totalIllusts) 插画") }
            if info.totalManga > 0 { parts.append("\(info.totalManga) 漫画") }
            if !parts.isEmpty { self.authorIdentity.subLabel.stringValue = parts.joined(separator: " · ") }
            if !self.followButton.pending { self.followButton.followed = info.followed }
            self.authorIdentity.needsLayout = true
            self.relayoutDocument()
        }
    }

    private func loadAuthorWorks(authorID: String, currentKey: String, gen g: Int) {
        let path = "/api/gallery/feed?" + GalleryAPI.qs([("source", "pixiv"), ("feed", "author"), ("author_id", authorID), ("mode", "all")])
        Task { @MainActor [weak self] in
            guard let out = try? await GalleryAPI.shared.json(path), let self, self.gen == g else { return }
            let raw = out["items"] as? [[String: Any]] ?? []
            let list = raw.compactMap(GalleryItem.init(remote:))
                .filter { $0.key != currentKey && !self.prefs.hides($0, inR18: false) }
            let clipped = Array(list.prefix(16))
            guard !clipped.isEmpty else { return }
            self.authorStrip.setItems(clipped, prefs: self.prefs, scale: self.scale)
            self.relayoutDocument()
        }
    }

    private func retryRelated() {
        relatedError = ""
        relatedExhausted = false
        loadMoreRelated()
    }

    private func loadMoreRelated(gen forcedGen: Int? = nil) {
        let g = forcedGen ?? gen
        guard let it = currentItem, it.isRemote, !relatedLoading, !relatedExhausted else { return }
        relatedLoading = true
        relatedError = ""
        relayoutDocument()
        var pairs: [(String, String)] = [("source", it.source), ("feed", "related"), ("id", it.id)]
        if !relatedNext.isEmpty { pairs.append(("next", relatedNext)) }
        let path = "/api/gallery/feed?" + GalleryAPI.qs(pairs)
        Task { @MainActor [weak self] in
            do {
                let out = try await GalleryAPI.shared.json(path)
                guard let self, self.gen == g else { return }
                let raw = out["items"] as? [[String: Any]] ?? []
                let parsed = raw.compactMap(GalleryItem.init(remote:))
                let fresh = parsed.filter { !self.prefs.hides($0, inR18: false) && self.relatedSeen.insert($0.key).inserted }
                self.relatedNext = out["next"] as? String ?? ""
                self.relatedExhausted = self.relatedNext.isEmpty
                self.relatedLoading = false
                self.relatedEmptyPages = fresh.isEmpty ? self.relatedEmptyPages + 1 : 0
                if self.relatedEmptyPages >= 3 { self.relatedExhausted = true }
                let gridW = min(1360, max(320, self.scroll.bounds.width) - 32)
                self.relatedGrid.append(fresh, width: gridW)
                self.relayoutDocument()
                if fresh.isEmpty && !self.relatedExhausted {
                    self.loadMoreRelated(gen: g)
                }
            } catch {
                guard let self, self.gen == g else { return }
                self.relatedLoading = false
                self.relatedError = (error as? GalleryError)?.message ?? "相似作品加载失败"
                self.relayoutDocument()
            }
        }
    }

    var firstRelatedItemList: [GalleryItem] { relatedGrid.items }
    var testSummary: String {
        "tags=\(tagButtons.count) caption=\(!captionLabel.stringValue.isEmpty) authorWorks=\(authorStrip.items.count) related=\(relatedGrid.items.count) followed=\(followButton.followed) loading=\(relatedLoading)"
    }
}

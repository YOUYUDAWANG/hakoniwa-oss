import AppKit

// 原生看图（样板）：瀑布流网格 + 浮在图上的玻璃工具条。照用户的 PinPix 做：
// 图就是卡片本身（间距 4、圆角 12，没有边框标题阴影），界面缩成浮在内容上的半透明胶囊，暖黑底，唯一的彩色是收藏的玫红。
// 大图在 GalleryViewer.swift。网页版功能更全（阅读器设置、屏蔽、回收站、设壁纸），样板没做的那些回网页版用。

// MARK: 小部件

/// 坐标从左上角算的容器；自己不接鼠标，空白处的点击和滚动漏给下面的图
final class PassthroughView: NSView {
    override var isFlipped: Bool { true }
    override func hitTest(_ point: NSPoint) -> NSView? {
        let v = super.hitTest(point)
        return v === self ? nil : v
    }
}

/// 系统菜单的一项，点了跑一段代码。设置、筛选、右键操作全用系统菜单，不自己画面板
@objc(HKActionMenuItem)
final class ActionMenuItem: NSMenuItem {
    private var handler: (() -> Void)?
    convenience init(_ title: String, checked: Bool = false, _ handler: @escaping () -> Void) {
        self.init(title: title, action: #selector(fire), keyEquivalent: "")
        target = self
        state = checked ? .on : .off
        self.handler = handler
    }
    @objc private func fire() { handler?() }
}
extension NSMenu {
    @discardableResult
    func add(_ title: String, checked: Bool = false, _ handler: @escaping () -> Void) -> NSMenuItem {
        let it = ActionMenuItem(title, checked: checked, handler)
        addItem(it)
        return it
    }
    func addSub(_ title: String, _ build: (NSMenu) -> Void) {
        let holder = NSMenuItem(title: title, action: nil, keyEquivalent: "")
        let sub = NSMenu(title: title)
        build(sub)
        holder.submenu = sub
        addItem(holder)
    }
    func addNote(_ title: String) {
        let it = NSMenuItem(title: title, action: nil, keyEquivalent: "")
        it.isEnabled = false
        addItem(it)
    }
}

/// 浮在内容上的毛玻璃胶囊（跟随箱庭浅色 / 画境深色外观）
/// 外层保留克制环境阴影，内层 clipHost 负责圆角裁切与 0.5pt 轮廓，避免浅色暖纸下融进白底插画。
final class GlassCapsule: NSView {
    private let clipHost = NSView()
    private let fx = NSVisualEffectView()
    private let tint = NSView()
    var radius: CGFloat? { didSet { needsLayout = true } }

    init(radius: CGFloat? = nil) {
        self.radius = radius
        super.init(frame: .zero)
        wantsLayer = true
        layer?.masksToBounds = false
        clipHost.wantsLayer = true
        clipHost.layer?.masksToBounds = true
        clipHost.layer?.cornerCurve = .continuous
        clipHost.layer?.borderWidth = 0.5
        clipHost.autoresizingMask = [.width, .height]
        addSubview(clipHost)
        fx.blendingMode = .withinWindow
        fx.state = .active
        fx.autoresizingMask = [.width, .height]
        clipHost.addSubview(fx)
        tint.wantsLayer = true
        tint.autoresizingMask = [.width, .height]
        clipHost.addSubview(tint)
        applyTheme()
    }
    required init?(coder: NSCoder) { fatalError() }
    override var isFlipped: Bool { true }
    override var mouseDownCanMoveWindow: Bool { false }
    func applyTheme() {
        fx.material = GalleryTheme.glassMaterial
        fx.appearance = GalleryTheme.appearance
        tint.layer?.backgroundColor = GalleryTheme.glass.cgColor
        clipHost.layer?.borderColor = GalleryTheme.glassBorder.cgColor
        layer?.shadowColor = GalleryTheme.glassShadow.cgColor
        layer?.shadowOpacity = 1
        layer?.shadowRadius = GalleryTheme.isLight ? 10 : 12
        layer?.shadowOffset = CGSize(width: 0, height: GalleryTheme.isLight ? -2 : -3)
        needsDisplay = true
    }
    override func layout() {
        super.layout()
        let r = radius ?? bounds.height / 2
        clipHost.frame = bounds
        fx.frame = bounds
        tint.frame = bounds
        clipHost.layer?.cornerRadius = r
        layer?.shadowPath = CGPath(roundedRect: bounds, cornerWidth: r, cornerHeight: r, transform: nil)
    }
    // 玻璃块上的空白处不把点击漏给下面的图
    override func mouseDown(with event: NSEvent) {}
}

/// 工具条里的文字或图标按钮：选中的靠亮度和字重区分，不加杂色，切态带平滑过渡
final class BarButton: NSView {
    var title: String { didSet { if oldValue != title { setAccessibilityLabel(title); needsDisplay = true } } }
    var symbol: String? { didSet { if oldValue != symbol { needsDisplay = true } } }
    var showsTitleWithSymbol = false { didSet { if oldValue != showsTitleWithSymbol { needsDisplay = true } } }
    var showDot = false { didSet { if oldValue != showDot { needsDisplay = true } } }
    var tint: NSColor? { didSet { needsDisplay = true } }
    var isOn = false { didSet { if oldValue != isOn { updatePillLayer(animated: true); needsDisplay = true } } }
    var onClick: (() -> Void)?
    private let pillLayer = CALayer()
    private var hovering = false
    private var pressed = false
    static let height: CGFloat = 28

    init(_ title: String, symbol: String? = nil, showsTitleWithSymbol: Bool = false, onClick: (() -> Void)? = nil) {
        self.title = title
        self.symbol = symbol
        self.showsTitleWithSymbol = showsTitleWithSymbol
        self.onClick = onClick
        super.init(frame: .zero)
        wantsLayer = true
        pillLayer.cornerCurve = .continuous
        layer?.addSublayer(pillLayer)
        setAccessibilityRole(.button)
        setAccessibilityLabel(title)
        if symbol != nil && !showsTitleWithSymbol { toolTip = title }
    }
    required init?(coder: NSCoder) { fatalError() }
    override var isFlipped: Bool { true }
    override var mouseDownCanMoveWindow: Bool { false }

    private var font: NSFont { .systemFont(ofSize: 13, weight: isOn ? .semibold : .medium) }
    var fittingWidth: CGFloat {
        if symbol != nil && !showsTitleWithSymbol { return 30 }
        let w = (title as NSString).size(withAttributes: [.font: NSFont.systemFont(ofSize: 13, weight: .semibold)]).width
        let symW: CGFloat = (symbol != nil && showsTitleWithSymbol) ? 16 : 0
        return ceil(w) + symW + 20
    }

    override func layout() {
        super.layout()
        CATransaction.begin()
        CATransaction.setDisableActions(true)
        let r = bounds.insetBy(dx: 0.5, dy: 0.5)
        pillLayer.frame = r
        pillLayer.cornerRadius = r.height / 2
        CATransaction.commit()
        updatePillLayer(animated: false)
    }

    private func updatePillLayer(animated: Bool) {
        CATransaction.begin()
        CATransaction.setAnimationDuration(animated ? GalleryMotion.quick : 0)
        CATransaction.setAnimationTimingFunction(GalleryMotion.ease)
        if pressed {
            pillLayer.backgroundColor = GalleryTheme.pillPressedFill.cgColor
            pillLayer.borderWidth = 0
        } else if isOn {
            pillLayer.backgroundColor = GalleryTheme.pillActiveFill.cgColor
            if GalleryTheme.pillActiveBorder != .clear {
                pillLayer.borderColor = GalleryTheme.pillActiveBorder.cgColor
                pillLayer.borderWidth = 0.5
            } else {
                pillLayer.borderWidth = 0
            }
        } else if hovering {
            pillLayer.backgroundColor = GalleryTheme.pillHoverFill.cgColor
            pillLayer.borderWidth = 0
        } else {
            pillLayer.backgroundColor = NSColor.clear.cgColor
            pillLayer.borderWidth = 0
        }
        CATransaction.commit()
    }

    override func updateTrackingAreas() {
        super.updateTrackingAreas()
        trackingAreas.forEach(removeTrackingArea)
        addTrackingArea(NSTrackingArea(rect: bounds, options: [.mouseEnteredAndExited, .activeInKeyWindow], owner: self))
    }
    override func mouseEntered(with event: NSEvent) { hovering = true; updatePillLayer(animated: true); needsDisplay = true }
    override func mouseExited(with event: NSEvent) { hovering = false; pressed = false; updatePillLayer(animated: true); needsDisplay = true }
    override func mouseDown(with event: NSEvent) { pressed = true; updatePillLayer(animated: true); needsDisplay = true }
    override func mouseUp(with event: NSEvent) {
        let inside = bounds.contains(convert(event.locationInWindow, from: nil))
        pressed = false; updatePillLayer(animated: true); needsDisplay = true
        if inside { onClick?() }
    }

    override func draw(_ dirtyRect: NSRect) {
        updatePillLayer(animated: false)
        let color: NSColor
        if let tint {
            color = tint
        } else if isOn || hovering {
            color = GalleryTheme.textPrimary
        } else {
            color = GalleryTheme.textSecondary
        }
        if let symbol, !showsTitleWithSymbol,
           let img = NSImage(systemSymbolName: symbol, accessibilityDescription: title)?
            .withSymbolConfiguration(.init(pointSize: 13, weight: .semibold).applying(.init(paletteColors: [color]))) {
            let s = img.size
            img.draw(in: NSRect(x: (bounds.width - s.width) / 2, y: (bounds.height - s.height) / 2, width: s.width, height: s.height))
            if showDot {
                let dot = NSRect(x: bounds.width - 8.5, y: 4.5, width: 4.5, height: 4.5)
                GalleryTheme.textPrimary.setFill()
                NSBezierPath(ovalIn: dot).fill()
            }
            return
        }
        let attr: [NSAttributedString.Key: Any] = [.font: font, .foregroundColor: color, .kern: -0.1]
        let size = (title as NSString).size(withAttributes: attr)
        if let symbol, showsTitleWithSymbol,
           let img = NSImage(systemSymbolName: symbol, accessibilityDescription: title)?
            .withSymbolConfiguration(.init(pointSize: 12, weight: .semibold).applying(.init(paletteColors: [color]))) {
            let s = img.size
            let spacing: CGFloat = 4
            let totalW = s.width + spacing + size.width
            let sx = (bounds.width - totalW) / 2
            img.draw(in: NSRect(x: sx, y: (bounds.height - s.height) / 2, width: s.width, height: s.height))
            (title as NSString).draw(at: NSPoint(x: sx + s.width + spacing, y: (bounds.height - size.height) / 2 - 0.5), withAttributes: attr)
        } else {
            (title as NSString).draw(at: NSPoint(x: (bounds.width - size.width) / 2, y: (bounds.height - size.height) / 2 - 0.5), withAttributes: attr)
        }
        if showDot {
            let dot = NSRect(x: bounds.width - 9, y: 5, width: 4.5, height: 4.5)
            GalleryTheme.textPrimary.setFill()
            NSBezierPath(ovalIn: dot).fill()
        }
    }
}

/// 现代无框胶囊动作按钮：彻底取代 AppKit 灰色 `.rounded` NSButton。
final class CapsuleActionButton: NSView {
    enum Style { case primary, secondary, destructive, ghost }

    var title: String {
        didSet {
            guard oldValue != title else { return }
            setAccessibilityLabel(title)
            invalidateIntrinsicContentSize()
            needsDisplay = true
        }
    }
    var symbol: String? {
        didSet {
            invalidateIntrinsicContentSize()
            needsDisplay = true
        }
    }
    var style: Style { didSet { needsDisplay = true } }
    var isEnabled = true {
        didSet {
            alphaValue = isEnabled ? 1 : 0.42
            needsDisplay = true
        }
    }
    var controlHeight: CGFloat = 32 {
        didSet {
            invalidateIntrinsicContentSize()
            needsDisplay = true
        }
    }
    var horizontalPadding: CGFloat = 16
    var fontSize: CGFloat = 13
    var onClick: (() -> Void)?

    private var hovering = false
    private var pressed = false

    init(
        _ title: String,
        symbol: String? = nil,
        style: Style = .secondary,
        height: CGFloat = 32,
        fontSize: CGFloat = 13,
        onClick: (() -> Void)? = nil
    ) {
        self.title = title
        self.symbol = symbol
        self.style = style
        self.controlHeight = height
        self.fontSize = fontSize
        self.onClick = onClick
        super.init(frame: .zero)
        wantsLayer = true
        setAccessibilityRole(.button)
        setAccessibilityLabel(title)
    }
    required init?(coder: NSCoder) { fatalError() }
    override var isFlipped: Bool { true }
    override var mouseDownCanMoveWindow: Bool { false }

    var fittingWidth: CGFloat {
        let weight: NSFont.Weight = (style == .primary || style == .destructive) ? .semibold : .medium
        let tw = title.isEmpty ? 0 : (title as NSString).size(withAttributes: [.font: NSFont.systemFont(ofSize: fontSize, weight: weight)]).width
        let sw: CGFloat = symbol != nil ? (title.isEmpty ? 16 : 19) : 0
        return ceil(tw + sw + horizontalPadding * 2)
    }

    override var intrinsicContentSize: NSSize {
        NSSize(width: fittingWidth, height: controlHeight)
    }

    override func updateTrackingAreas() {
        super.updateTrackingAreas()
        trackingAreas.forEach(removeTrackingArea)
        addTrackingArea(NSTrackingArea(rect: bounds, options: [.mouseEnteredAndExited, .activeInKeyWindow], owner: self))
    }
    override func mouseEntered(with event: NSEvent) { guard isEnabled else { return }; hovering = true; needsDisplay = true }
    override func mouseExited(with event: NSEvent) { hovering = false; pressed = false; needsDisplay = true }
    override func mouseDown(with event: NSEvent) { guard isEnabled else { return }; pressed = true; needsDisplay = true }
    override func mouseUp(with event: NSEvent) {
        let inside = bounds.contains(convert(event.locationInWindow, from: nil))
        pressed = false; needsDisplay = true
        if inside && isEnabled { onClick?() }
    }

    override func draw(_ dirtyRect: NSRect) {
        let rect = bounds.insetBy(dx: 0.5, dy: 0.5)
        let r = rect.height / 2
        let path = NSBezierPath(roundedRect: rect, xRadius: r, yRadius: r)
        let fg: NSColor
        switch style {
        case .primary:
            let alpha: CGFloat = pressed ? 0.78 : (hovering ? 0.90 : 1.0)
            GalleryTheme.primaryActionFill.withAlphaComponent(alpha).setFill()
            path.fill()
            fg = GalleryTheme.primaryActionText
        case .secondary:
            let bg = pressed ? GalleryTheme.pillPressedFill : (hovering ? GalleryTheme.chipHover : GalleryTheme.chipFill)
            bg.setFill()
            path.fill()
            GalleryTheme.chipBorder.setStroke()
            path.lineWidth = 0.5
            path.stroke()
            fg = GalleryTheme.textPrimary
        case .destructive:
            let alpha: CGFloat = pressed ? 0.80 : (hovering ? 0.92 : 1.0)
            GalleryTheme.destructiveFill.withAlphaComponent(alpha).setFill()
            path.fill()
            fg = .white
        case .ghost:
            if pressed || hovering {
                (pressed ? GalleryTheme.pillPressedFill : GalleryTheme.pillHoverFill).setFill()
                path.fill()
            }
            fg = hovering ? GalleryTheme.textPrimary : GalleryTheme.textSecondary
        }

        let weight: NSFont.Weight = (style == .primary || style == .destructive) ? .semibold : .medium
        let attr: [NSAttributedString.Key: Any] = [.font: NSFont.systemFont(ofSize: fontSize, weight: weight), .foregroundColor: fg, .kern: -0.1]
        let textSize = title.isEmpty ? .zero : (title as NSString).size(withAttributes: attr)

        if let symbol, let img = NSImage(systemSymbolName: symbol, accessibilityDescription: title)?
            .withSymbolConfiguration(.init(pointSize: max(11, fontSize - 0.5), weight: weight).applying(.init(paletteColors: [fg]))) {
            let s = img.size
            let gap: CGFloat = title.isEmpty ? 0 : 5
            let totalW = s.width + gap + textSize.width
            let sx = (bounds.width - totalW) / 2
            img.draw(in: NSRect(x: sx, y: (bounds.height - s.height) / 2, width: s.width, height: s.height))
            if !title.isEmpty {
                (title as NSString).draw(at: NSPoint(x: sx + s.width + gap, y: (bounds.height - textSize.height) / 2 - 0.5), withAttributes: attr)
            }
        } else if !title.isEmpty {
            (title as NSString).draw(at: NSPoint(x: (bounds.width - textSize.width) / 2, y: (bounds.height - textSize.height) / 2 - 0.5), withAttributes: attr)
        }
    }
}

/// 自绘单色极细胶囊进度滑杆：暖白/暖墨轨，彻底取代刺眼系统蓝 NSSlider。
final class CapsuleProgressSlider: NSView {
    var minValue: Double = 0 { didSet { needsDisplay = true } }
    var maxValue: Double = 1 { didSet { needsDisplay = true } }
    var doubleValue: Double = 0 { didSet { needsDisplay = true } }
    var isEnabled: Bool = true { didSet { alphaValue = isEnabled ? 1 : 0.35; needsDisplay = true } }
    var onValueChanged: ((Double) -> Void)?

    private var hovering = false
    private var dragging = false

    override init(frame: NSRect) {
        super.init(frame: frame)
        wantsLayer = true
        setAccessibilityRole(.slider)
    }
    required init?(coder: NSCoder) { fatalError() }
    override var isFlipped: Bool { true }
    override var mouseDownCanMoveWindow: Bool { false }

    private var fraction: CGFloat {
        let span = maxValue - minValue
        guard span > 0 else { return 0 }
        return CGFloat(min(1, max(0, (doubleValue - minValue) / span)))
    }

    override func updateTrackingAreas() {
        super.updateTrackingAreas()
        trackingAreas.forEach(removeTrackingArea)
        addTrackingArea(NSTrackingArea(rect: bounds, options: [.mouseEnteredAndExited, .activeInKeyWindow], owner: self))
    }
    override func mouseEntered(with event: NSEvent) { hovering = true; needsDisplay = true }
    override func mouseExited(with event: NSEvent) { hovering = false; needsDisplay = true }

    private func updateFromEvent(_ event: NSEvent) {
        guard isEnabled, bounds.width > 12 else { return }
        let p = convert(event.locationInWindow, from: nil)
        let pad: CGFloat = 7
        let ratio = min(1, max(0, (p.x - pad) / max(1, bounds.width - pad * 2)))
        let nextVal = minValue + Double(ratio) * (maxValue - minValue)
        if abs(nextVal - doubleValue) > 0.0001 {
            doubleValue = nextVal
            onValueChanged?(nextVal)
        }
    }

    override func mouseDown(with event: NSEvent) {
        guard isEnabled else { return }
        dragging = true
        updateFromEvent(event)
        needsDisplay = true
    }
    override func mouseDragged(with event: NSEvent) {
        guard isEnabled, dragging else { return }
        updateFromEvent(event)
    }
    override func mouseUp(with event: NSEvent) {
        if dragging {
            updateFromEvent(event)
            dragging = false
            needsDisplay = true
        }
    }

    override func draw(_ dirtyRect: NSRect) {
        let pad: CGFloat = 7
        let trackW = max(8, bounds.width - pad * 2)
        let trackH: CGFloat = (hovering || dragging) ? 4.5 : 3.5
        let trackY = (bounds.height - trackH) / 2
        let trackRect = NSRect(x: pad, y: trackY, width: trackW, height: trackH)
        let trackPath = NSBezierPath(roundedRect: trackRect, xRadius: trackH / 2, yRadius: trackH / 2)
        GalleryTheme.sliderTrack.setFill()
        trackPath.fill()

        let frac = fraction
        let fillW = max(trackH, trackW * frac)
        if frac > 0 || maxValue > minValue {
            let fillRect = NSRect(x: pad, y: trackY, width: min(trackW, fillW), height: trackH)
            let fillPath = NSBezierPath(roundedRect: fillRect, xRadius: trackH / 2, yRadius: trackH / 2)
            GalleryTheme.sliderFill.setFill()
            fillPath.fill()
        }

        let knobSize: CGFloat = dragging ? 13 : (hovering ? 11.5 : 9.5)
        let knobX = pad + trackW * frac - knobSize / 2
        let knobY = (bounds.height - knobSize) / 2
        let knobRect = NSRect(x: knobX, y: knobY, width: knobSize, height: knobSize)
        GalleryTheme.sliderFill.setFill()
        NSBezierPath(ovalIn: knobRect).fill()
    }
}

/// 自绘单色极细进度条（取代系统蓝 NSProgressIndicator 水平条）。
final class CapsuleProgressBar: NSView {
    var progress: CGFloat = 0 { didSet { needsDisplay = true } }
    override init(frame: NSRect) { super.init(frame: frame); wantsLayer = true }
    required init?(coder: NSCoder) { fatalError() }
    override var isFlipped: Bool { true }
    override func draw(_ dirtyRect: NSRect) {
        let h = min(bounds.height, 4)
        let y = (bounds.height - h) / 2
        let full = NSRect(x: 0, y: y, width: bounds.width, height: h)
        GalleryTheme.sliderTrack.setFill()
        NSBezierPath(roundedRect: full, xRadius: h / 2, yRadius: h / 2).fill()
        let clamped = min(1, max(0, progress))
        if clamped > 0 {
            let fill = NSRect(x: 0, y: y, width: max(h, bounds.width * clamped), height: h)
            GalleryTheme.sliderFill.setFill()
            NSBezierPath(roundedRect: fill, xRadius: h / 2, yRadius: h / 2).fill()
        }
    }
}

/// 轻盈内联确认浮条（取代阻塞大图标 NSAlert().runModal()）。
final class InlineConfirmBar: NSView {
    private let capsule = GlassCapsule(radius: 18)
    private let titleLabel = NSTextField(labelWithString: "")
    private let detailLabel = NSTextField(labelWithString: "")
    private let cancelBtn: CapsuleActionButton
    private let confirmBtn: CapsuleActionButton
    var onCancel: (() -> Void)?
    var onConfirm: (() -> Void)?

    init(title: String, detail: String, confirmTitle: String = "永久删除") {
        cancelBtn = CapsuleActionButton("取消", style: .secondary, height: 28, fontSize: 12.5)
        confirmBtn = CapsuleActionButton(confirmTitle, style: .destructive, height: 28, fontSize: 12.5)
        super.init(frame: .zero)
        wantsLayer = true
        addSubview(capsule)

        titleLabel.stringValue = title
        titleLabel.font = .systemFont(ofSize: 13, weight: .semibold)
        titleLabel.lineBreakMode = .byTruncatingTail
        capsule.addSubview(titleLabel)

        detailLabel.stringValue = detail
        detailLabel.font = .systemFont(ofSize: 11.5, weight: .regular)
        detailLabel.lineBreakMode = .byTruncatingTail
        capsule.addSubview(detailLabel)

        cancelBtn.onClick = { [weak self] in self?.onCancel?() }
        confirmBtn.onClick = { [weak self] in self?.onConfirm?() }
        capsule.addSubview(cancelBtn)
        capsule.addSubview(confirmBtn)
        applyTheme()
    }
    required init?(coder: NSCoder) { fatalError() }
    override var isFlipped: Bool { true }
    override var acceptsFirstResponder: Bool { true }

    func applyTheme() {
        capsule.applyTheme()
        titleLabel.textColor = GalleryTheme.textPrimary
        detailLabel.textColor = GalleryTheme.textSecondary
        cancelBtn.needsDisplay = true
        confirmBtn.needsDisplay = true
    }

    override func layout() {
        super.layout()
        titleLabel.sizeToFit()
        detailLabel.sizeToFit()
        let textW = min(380, max(titleLabel.frame.width, detailLabel.frame.width))
        let cw = cancelBtn.fittingWidth
        let dw = confirmBtn.fittingWidth
        let totalW = min(bounds.width - 32, 18 + textW + 18 + cw + 8 + dw + 14)
        let h: CGFloat = detailLabel.stringValue.isEmpty ? 46 : 56
        capsule.frame = NSRect(x: (bounds.width - totalW) / 2, y: bounds.height - h - 24, width: totalW, height: h)
        let rightButtonsW = cw + 8 + dw
        let availTextW = max(100, totalW - 18 - 14 - rightButtonsW - 14)
        if detailLabel.stringValue.isEmpty {
            titleLabel.frame = NSRect(x: 18, y: (h - titleLabel.frame.height) / 2, width: availTextW, height: titleLabel.frame.height)
            detailLabel.isHidden = true
        } else {
            detailLabel.isHidden = false
            titleLabel.frame = NSRect(x: 18, y: 11, width: availTextW, height: 17)
            detailLabel.frame = NSRect(x: 18, y: 30, width: availTextW, height: 15)
        }
        confirmBtn.frame = NSRect(x: totalW - 12 - dw, y: (h - 28) / 2, width: dw, height: 28)
        cancelBtn.frame = NSRect(x: confirmBtn.frame.minX - 8 - cw, y: (h - 28) / 2, width: cw, height: 28)
    }

    override func mouseDown(with event: NSEvent) {
        let p = convert(event.locationInWindow, from: nil)
        if !capsule.frame.contains(p) { onCancel?() }
    }

    override func keyDown(with event: NSEvent) {
        if event.keyCode == 53 { onCancel?() }
        else if event.keyCode == 36 || event.keyCode == 76 { onConfirm?() }
        else { super.keyDown(with: event) }
    }
}

/// 现代半透明浮层 Popover 面板：支持连续多选不自动关闭（用于 Pixiv 多维筛选与画廊设置）。
final class GalleryPopoverContentController: NSViewController {
    struct ChipOption {
        let title: String
        let active: Bool
        let destructive: Bool
        let action: () -> Void
        init(_ title: String, active: Bool = false, destructive: Bool = false, action: @escaping () -> Void) {
            self.title = title; self.active = active; self.destructive = destructive; self.action = action
        }
    }
    struct Section {
        let title: String
        let options: [ChipOption]
    }
    struct ActionLink {
        let title: String
        let symbol: String?
        let active: Bool
        let action: () -> Void
    }

    private final class FlippedRoot: NSView { override var isFlipped: Bool { true } }

    private let headerTitle: String
    private let headerResetTitle: String?
    private let onHeaderReset: (() -> Void)?
    private let sectionsProvider: () -> [Section]
    private let footerActionsProvider: () -> [ActionLink]
    private let panelWidth: CGFloat

    private let scroll = NSScrollView()
    private let doc = FlippedRoot()
    private let titleLabel = NSTextField(labelWithString: "")
    private var resetBtn: CapsuleActionButton?
    private var sectionViews: [NSView] = []

    init(
        title: String,
        width: CGFloat = 340,
        resetTitle: String? = nil,
        onReset: (() -> Void)? = nil,
        sections: @escaping () -> [Section],
        footerActions: @escaping () -> [ActionLink] = { [] }
    ) {
        self.headerTitle = title
        self.panelWidth = width
        self.headerResetTitle = resetTitle
        self.onHeaderReset = onReset
        self.sectionsProvider = sections
        self.footerActionsProvider = footerActions
        super.init(nibName: nil, bundle: nil)
    }
    required init?(coder: NSCoder) { fatalError() }

    override func loadView() {
        let root = FlippedRoot(frame: NSRect(x: 0, y: 0, width: panelWidth, height: 320))
        root.wantsLayer = true
        view = root

        titleLabel.stringValue = headerTitle
        titleLabel.font = .systemFont(ofSize: 13.5, weight: .semibold)
        root.addSubview(titleLabel)

        if let headerResetTitle, let onHeaderReset {
            let b = CapsuleActionButton(headerResetTitle, style: .ghost, height: 24, fontSize: 12) { [weak self] in
                onHeaderReset()
                self?.rebuild()
            }
            b.horizontalPadding = 10
            root.addSubview(b)
            resetBtn = b
        }

        scroll.drawsBackground = false
        scroll.hasVerticalScroller = true
        scroll.scrollerStyle = .overlay
        scroll.autohidesScrollers = true
        scroll.documentView = doc
        root.addSubview(scroll)

        rebuild()
    }

    func rebuild() {
        view.appearance = GalleryTheme.appearance
        view.layer?.backgroundColor = GalleryTheme.ink.withAlphaComponent(GalleryTheme.isLight ? 0.55 : 0.45).cgColor
        titleLabel.textColor = GalleryTheme.textPrimary
        resetBtn?.needsDisplay = true

        doc.subviews.forEach { $0.removeFromSuperview() }
        sectionViews.removeAll()

        let padX: CGFloat = 16
        let innerW = panelWidth - padX * 2
        var y: CGFloat = 6

        let sections = sectionsProvider()
        for (sIdx, sec) in sections.enumerated() {
            if sIdx > 0 {
                let div = NSView(frame: NSRect(x: padX, y: y, width: innerW, height: 0.5))
                div.wantsLayer = true
                div.layer?.backgroundColor = GalleryTheme.detailDivider.cgColor
                doc.addSubview(div)
                y += 10
            }
            let lbl = NSTextField(labelWithString: sec.title)
            lbl.font = .systemFont(ofSize: 11.5, weight: .semibold)
            lbl.textColor = GalleryTheme.textMuted
            lbl.sizeToFit()
            lbl.frame = NSRect(x: padX, y: y, width: innerW, height: 16)
            doc.addSubview(lbl)
            y += 22

            var cx: CGFloat = padX
            let chipH: CGFloat = 26
            let gapX: CGFloat = 6
            let gapY: CGFloat = 6
            for opt in sec.options {
                let style: CapsuleActionButton.Style = opt.destructive ? .destructive : (opt.active ? .primary : .secondary)
                let btn = CapsuleActionButton(opt.title, style: style, height: chipH, fontSize: 12) { [weak self] in
                    opt.action()
                    self?.rebuild()
                }
                btn.horizontalPadding = 11
                let bw = min(innerW, btn.fittingWidth)
                if cx > padX, cx + bw > padX + innerW {
                    cx = padX
                    y += chipH + gapY
                }
                btn.frame = NSRect(x: cx, y: y, width: bw, height: chipH)
                doc.addSubview(btn)
                cx += bw + gapX
            }
            y += chipH + 12
        }

        let footers = footerActionsProvider()
        if !footers.isEmpty {
            let div = NSView(frame: NSRect(x: padX, y: y, width: innerW, height: 0.5))
            div.wantsLayer = true
            div.layer?.backgroundColor = GalleryTheme.detailDivider.cgColor
            doc.addSubview(div)
            y += 10
            for item in footers {
                let btn = CapsuleActionButton(item.title, symbol: item.symbol, style: item.active ? .primary : .secondary, height: 30, fontSize: 12.5) { [weak self] in
                    item.action()
                    self?.rebuild()
                }
                btn.frame = NSRect(x: padX, y: y, width: innerW, height: 30)
                doc.addSubview(btn)
                y += 36
            }
            y += 4
        }

        let headH: CGFloat = 40
        titleLabel.sizeToFit()
        titleLabel.frame = NSRect(x: padX, y: (headH - titleLabel.frame.height) / 2 + 2, width: innerW - 64, height: titleLabel.frame.height)
        if let rb = resetBtn {
            let rw = rb.fittingWidth
            rb.frame = NSRect(x: panelWidth - padX - rw, y: (headH - 24) / 2 + 2, width: rw, height: 24)
        }

        let contentH = y + 6
        let maxPanelH: CGFloat = 540
        let totalH = min(maxPanelH, headH + contentH)
        preferredContentSize = NSSize(width: panelWidth, height: totalH)
        view.frame = NSRect(x: 0, y: 0, width: panelWidth, height: totalH)
        scroll.frame = NSRect(x: 0, y: headH, width: panelWidth, height: totalH - headH)
        doc.frame = NSRect(x: 0, y: 0, width: panelWidth, height: contentH)
    }
}

/// 箱庭一体化顶栏的无边框圆形图标按钮（与网页 .sp-topbar .sp-posture-tab / .sp-top-pill 同款视觉）
final class TopbarIconButton: NSView {
    let id: String
    var symbol: String { didSet { needsDisplay = true } }
    var isOn = false { didSet { needsDisplay = true } }
    var unread = false { didSet { needsDisplay = true } }
    var onClick: (() -> Void)?
    private var hovering = false
    private var pressed = false
    static let size: CGFloat = 32

    init(id: String, title: String, symbol: String, tip: String? = nil, onClick: (() -> Void)? = nil) {
        self.id = id
        self.symbol = symbol
        self.onClick = onClick
        super.init(frame: NSRect(x: 0, y: 0, width: Self.size, height: Self.size))
        setAccessibilityRole(.button)
        setAccessibilityLabel(title)
        toolTip = tip ?? title
    }
    required init?(coder: NSCoder) { fatalError() }
    override var isFlipped: Bool { true }
    override var mouseDownCanMoveWindow: Bool { false }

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
        if pressed {
            GalleryTheme.pillPressedFill.setFill()
            NSBezierPath(ovalIn: bounds).fill()
        } else if isOn {
            GalleryTheme.topbarActiveBg.setFill()
            NSBezierPath(ovalIn: bounds).fill()
        } else if hovering {
            GalleryTheme.pillHoverFill.setFill()
            NSBezierPath(ovalIn: bounds).fill()
        }
        let color: NSColor
        if isOn {
            color = GalleryTheme.topbarActiveAccent
        } else if hovering {
            color = GalleryTheme.textPrimary
        } else {
            color = GalleryTheme.textSecondary
        }
        let weight: NSFont.Weight = isOn ? .semibold : .medium
        if let img = NSImage(systemSymbolName: symbol, accessibilityDescription: accessibilityLabel())?
            .withSymbolConfiguration(.init(pointSize: 15, weight: weight).applying(.init(paletteColors: [color]))) {
            let s = img.size
            img.draw(in: NSRect(x: (bounds.width - s.width) / 2, y: (bounds.height - s.height) / 2, width: s.width, height: s.height))
        }
        if unread {
            let dot = NSRect(x: bounds.width - 9.5, y: 4.5, width: 6, height: 6)
            GalleryTheme.unreadDot.setFill()
            NSBezierPath(ovalIn: dot).fill()
        }
    }
}

// MARK: 瀑布流

@objc(HKMasonryLayout)
final class MasonryLayout: NSCollectionViewLayout {
    var columns = 4
    var gap: CGFloat = GalleryTheme.gap
    var topPad: CGFloat = 0
    var aspects: [CGFloat] = []
    private(set) var frames: [CGRect] = []
    private(set) var columnOf: [Int] = []
    private(set) var columnWidth: CGFloat = 0
    private var contentHeight: CGFloat = 0
    private var preparedWidth: CGFloat = -1
    private var cachedAttrs: [NSCollectionViewLayoutAttributes] = []
    private var buckets: [Int: [NSCollectionViewLayoutAttributes]] = [:]
    private static let bucketH: CGFloat = 512

    override func prepare() {
        super.prepare()
        guard let cv = collectionView else { return }
        let width = cv.enclosingScrollView?.contentSize.width ?? cv.bounds.width
        preparedWidth = width
        let n = max(1, columns)
        columnWidth = floor((width - gap * CGFloat(n + 1)) / CGFloat(n))
        var heights = [CGFloat](repeating: topPad, count: n)
        frames.removeAll(keepingCapacity: true)
        columnOf.removeAll(keepingCapacity: true)
        cachedAttrs.removeAll(keepingCapacity: true)
        buckets.removeAll(keepingCapacity: true)
        for (idx, a) in aspects.enumerated() {
            // 放进最矮的那一列
            var c = 0
            for i in 1..<n where heights[i] < heights[c] - 0.5 { c = i }
            let h = round(columnWidth * a)
            let rect = CGRect(x: gap + CGFloat(c) * (columnWidth + gap), y: heights[c], width: columnWidth, height: h)
            frames.append(rect)
            columnOf.append(c)
            let attr = NSCollectionViewLayoutAttributes(forItemWith: IndexPath(item: idx, section: 0))
            attr.frame = rect
            cachedAttrs.append(attr)
            let b0 = Int(floor(rect.minY / Self.bucketH))
            let b1 = Int(floor(rect.maxY / Self.bucketH))
            for b in b0...b1 { buckets[b, default: []].append(attr) }
            heights[c] += h + gap
        }
        contentHeight = (heights.max() ?? topPad) + 24
    }

    override var collectionViewContentSize: NSSize { NSSize(width: preparedWidth, height: contentHeight) }

    override func layoutAttributesForElements(in rect: NSRect) -> [NSCollectionViewLayoutAttributes] {
        guard !cachedAttrs.isEmpty else { return [] }
        let b0 = Int(floor(rect.minY / Self.bucketH))
        let b1 = Int(floor(rect.maxY / Self.bucketH))
        var out: [NSCollectionViewLayoutAttributes] = []
        var seen = Set<Int>()
        for b in b0...b1 {
            guard let list = buckets[b] else { continue }
            for a in list {
                let i = a.indexPath?.item ?? -1
                if i >= 0, a.frame.intersects(rect), seen.insert(i).inserted {
                    out.append(a)
                }
            }
        }
        return out
    }

    override func layoutAttributesForItem(at indexPath: IndexPath) -> NSCollectionViewLayoutAttributes? {
        guard indexPath.item >= 0, indexPath.item < cachedAttrs.count else { return nil }
        return cachedAttrs[indexPath.item]
    }

    override func shouldInvalidateLayout(forBoundsChange newBounds: NSRect) -> Bool {
        abs(newBounds.width - preparedWidth) > 0.5
    }
}

@objc(HKTileView)
final class TileView: NSView {
    private let imageLayer = CALayer()
    private let badges = CALayer()
    private let checkBadge = CALayer()
    private let failedLayer = CATextLayer()
    private var task: Task<Void, Never>?
    private var shownPath = ""
    private(set) var loadFailed = false
    private var lastConfig: (item: GalleryItem, prefs: GalleryPrefs, widthPt: CGFloat, scale: CGFloat)?

    override init(frame: NSRect) {
        super.init(frame: frame)
        wantsLayer = true
        layer?.cornerRadius = GalleryTheme.tileRadius
        layer?.cornerCurve = .continuous
        layer?.masksToBounds = true
        layer?.backgroundColor = GalleryTheme.tilePlaceholder.cgColor
        imageLayer.contentsGravity = .resizeAspectFill
        imageLayer.actions = ["contents": NSNull(), "bounds": NSNull(), "position": NSNull()]
        layer?.addSublayer(imageLayer)
        failedLayer.string = "加载失败\n点此重试"
        failedLayer.fontSize = 11.5
        failedLayer.alignmentMode = .center
        failedLayer.isWrapped = true
        failedLayer.foregroundColor = GalleryTheme.textSecondary.cgColor
        failedLayer.contentsScale = 2
        failedLayer.isHidden = true
        failedLayer.actions = ["bounds": NSNull(), "position": NSNull(), "hidden": NSNull()]
        layer?.addSublayer(failedLayer)
        badges.actions = ["sublayers": NSNull(), "bounds": NSNull(), "position": NSNull()]
        layer?.addSublayer(badges)
        checkBadge.isHidden = true
        checkBadge.actions = ["bounds": NSNull(), "position": NSNull(), "hidden": NSNull(), "contents": NSNull(), "backgroundColor": NSNull()]
        layer?.addSublayer(checkBadge)
    }
    required init?(coder: NSCoder) { fatalError() }
    override var isFlipped: Bool { true }
    override var mouseDownCanMoveWindow: Bool { false }

    override func layout() {
        super.layout()
        imageLayer.frame = bounds
        let fh: CGFloat = 34
        failedLayer.frame = CGRect(x: 8, y: max(0, (bounds.height - fh) / 2), width: max(0, bounds.width - 16), height: fh)
        if hasBadges {
            badges.frame = bounds
            layoutBadges()
        }
        layoutCheckBadge()
    }

    var selectedRing = false {
        didSet { updateBorder() }
    }

    var inMultiSelect = false {
        didSet { updateBorder(); rebuildCheckBadge() }
    }

    var multiSelected = false {
        didSet { updateBorder(); rebuildCheckBadge() }
    }

    private func updateBorder() {
        if multiSelected {
            layer?.borderWidth = 2.5
            layer?.borderColor = GalleryTheme.selectedRing.cgColor
        } else if selectedRing {
            layer?.borderWidth = 2.5
            layer?.borderColor = GalleryTheme.selectedRing.cgColor
        } else {
            layer?.borderWidth = 0
        }
    }

    private func rebuildCheckBadge() {
        checkBadge.sublayers?.forEach { $0.removeFromSuperlayer() }
        guard inMultiSelect else {
            checkBadge.isHidden = true
            badges.isHidden = false
            return
        }
        badges.isHidden = true
        checkBadge.isHidden = false
        let sz: CGFloat = 22
        checkBadge.bounds = CGRect(x: 0, y: 0, width: sz, height: sz)
        checkBadge.cornerRadius = sz / 2
        if multiSelected {
            checkBadge.backgroundColor = GalleryTheme.primaryActionFill.cgColor
            checkBadge.borderWidth = 1
            checkBadge.borderColor = GalleryTheme.primaryActionText.withAlphaComponent(0.35).cgColor
            if let img = NSImage(systemSymbolName: "checkmark", accessibilityDescription: "已选")?
                .withSymbolConfiguration(.init(pointSize: 11, weight: .bold).applying(.init(paletteColors: [GalleryTheme.primaryActionText]))),
               let cg = img.cgImage(forProposedRect: nil, context: nil, hints: nil) {
                let icon = CALayer()
                icon.contents = cg
                icon.contentsGravity = .center
                icon.contentsScale = window?.backingScaleFactor ?? 2
                icon.frame = CGRect(x: 0, y: 0, width: sz, height: sz)
                checkBadge.addSublayer(icon)
            }
        } else {
            checkBadge.backgroundColor = NSColor.black.withAlphaComponent(0.36).cgColor
            checkBadge.borderWidth = 1.25
            checkBadge.borderColor = NSColor.white.withAlphaComponent(0.82).cgColor
        }
        layoutCheckBadge()
    }

    private func layoutCheckBadge() {
        guard !checkBadge.isHidden else { return }
        CATransaction.begin(); CATransaction.setDisableActions(true)
        let sz = checkBadge.bounds.width
        checkBadge.position = CGPoint(x: bounds.width - 8 - sz / 2, y: 8 + sz / 2)
        CATransaction.commit()
    }

    func applyTheme() {
        layer?.backgroundColor = GalleryTheme.tilePlaceholder.cgColor
        failedLayer.foregroundColor = GalleryTheme.textSecondary.cgColor
        updateBorder()
        if inMultiSelect { rebuildCheckBadge() }
    }

    /// 当前格子已经画出来的图（供大图首开垫底和过渡，避免内存缓存被回收时黑屏闪烁）
    var displayedImage: CGImage? {
        guard let c = imageLayer.contents, CFGetTypeID(c as CFTypeRef) == CGImage.typeID else { return nil }
        return (c as! CGImage)
    }

    func setPressed(_ on: Bool) {
        CATransaction.begin()
        CATransaction.setAnimationDuration(on ? 0.06 : GalleryMotion.quick)
        let s: CGFloat = on ? 0.975 : 1
        // 围着中心缩
        var t = CATransform3DMakeTranslation(bounds.midX, bounds.midY, 0)
        t = CATransform3DScale(t, s, s, 1)
        t = CATransform3DTranslate(t, -bounds.midX, -bounds.midY, 0)
        layer?.transform = on ? t : CATransform3DIdentity
        CATransaction.commit()
    }

    private enum BadgeContent {
        case text(String, NSColor)
        case symbol(String, NSColor)
    }
    private var badgeSpecs: [(content: BadgeContent, corner: Int)] = []   // corner: 0 左上 1 右上 2 右下
    private var hasBadges = false

    func configure(_ it: GalleryItem, prefs: GalleryPrefs, widthPt: CGFloat, scale: CGFloat) {
        task?.cancel()
        lastConfig = (it, prefs, widthPt, scale)
        loadFailed = false
        failedLayer.isHidden = true
        failedLayer.contentsScale = scale
        let cellPx = widthPt * scale
        // 列宽比 pixiv 缩略图（宽 600）还大时直接用 1200 那档，不糊
        let path = (cellPx > 660 && it.source == "pixiv" && !it.regular.isEmpty) ? it.regular : it.thumb
        let fallback = (path == it.thumb) ? it.thumbFallback : it.regularFallback
        let cid = (path == it.thumb) ? it.cacheID("t") : ""
        let logical = cid.isEmpty ? path : cid
        let real = (it.w > 0 && it.h > 0) ? min(4, it.h / it.w) : it.aspect
        let cropGain = max(1, it.aspect / max(0.35, real))
        let want = GalleryImages.bucket(cellPx * max(1, real) * cropGain)

        badgeSpecs = []
        if it.pages > 1 { badgeSpecs.append((.text("\(it.pages)P", .white.withAlphaComponent(0.95)), 1)) }
        else if it.isAnimatedMedia { badgeSpecs.append((.text("动图", .white.withAlphaComponent(0.95)), 1)) }
        if prefs.badgeAI, it.ai { badgeSpecs.append((.text("AI", .white.withAlphaComponent(0.88)), 0)) }
        if prefs.badgeSaved, it.faved { badgeSpecs.append((.symbol("heart.fill", GalleryTheme.rose), 2)) }
        if !badgeSpecs.isEmpty || hasBadges { rebuildBadges() }

        if let img = GalleryImages.shared.cached(logical, maxPixel: want) {
            imageLayer.removeAllAnimations()
            imageLayer.opacity = 1
            imageLayer.contents = img
            shownPath = logical
            return
        }
        let under = shownPath == logical ? imageLayer.contents : GalleryImages.shared.anyCached(logical)
        imageLayer.contents = under
        shownPath = under == nil ? "" : logical
        task = Task { @MainActor [weak self] in
            // 快速滑过的格子不发请求（25ms 轻防抖，正常滚动零滞涩）
            try? await Task.sleep(nanoseconds: 25_000_000)
            if Task.isCancelled { return }
            let img = await GalleryImages.shared.load(path, fallback: fallback, cacheID: cid, maxPixel: want)
            guard let self, !Task.isCancelled else { return }
            guard let img else {
                if self.imageLayer.contents == nil {
                    self.loadFailed = true
                    self.failedLayer.isHidden = false
                }
                return
            }
            self.loadFailed = false
            self.failedLayer.isHidden = true
            let fresh = self.imageLayer.contents == nil
            self.imageLayer.contents = img
            self.shownPath = logical
            if fresh {
                let fade = CABasicAnimation(keyPath: "opacity")
                fade.fromValue = 0; fade.toValue = 1; fade.duration = 0.12
                fade.timingFunction = CAMediaTimingFunction(name: .easeOut)
                self.imageLayer.add(fade, forKey: "fade")
            }
        }
    }

    func retryLoad() {
        guard let cfg = lastConfig else { return }
        configure(cfg.item, prefs: cfg.prefs, widthPt: cfg.widthPt, scale: cfg.scale)
    }

    func reset() {
        task?.cancel(); task = nil
        imageLayer.contents = nil
        shownPath = ""
        loadFailed = false
        failedLayer.isHidden = true
        lastConfig = nil
        selectedRing = false
        inMultiSelect = false
        multiSelected = false
        alphaValue = 1
        layer?.transform = CATransform3DIdentity
    }

    private func rebuildBadges() {
        badges.sublayers?.forEach { $0.removeFromSuperlayer() }
        hasBadges = !badgeSpecs.isEmpty
        guard hasBadges else { return }
        badges.frame = bounds
        let scale = window?.backingScaleFactor ?? 2
        for spec in badgeSpecs {
            let box = CALayer()
            box.backgroundColor = NSColor(srgbRed: 0.067, green: 0.067, blue: 0.063, alpha: 0.48).cgColor
            box.borderWidth = 0.5
            box.borderColor = NSColor.white.withAlphaComponent(0.14).cgColor
            box.cornerCurve = .continuous
            box.setValue(spec.corner, forKey: "hkCorner")
            switch spec.content {
            case let .text(label, color):
                let font = NSFont.monospacedDigitSystemFont(ofSize: 10, weight: .semibold)
                let size = (label as NSString).size(withAttributes: [.font: font])
                let h: CGFloat = 17
                box.cornerRadius = h / 2
                box.bounds = CGRect(x: 0, y: 0, width: ceil(size.width) + 11, height: h)
                let text = CATextLayer()
                text.string = NSAttributedString(string: label, attributes: [.font: font, .foregroundColor: color])
                text.contentsScale = scale
                text.alignmentMode = .center
                text.frame = CGRect(x: 0, y: (h - ceil(size.height)) / 2, width: box.bounds.width, height: ceil(size.height))
                box.addSublayer(text)
            case let .symbol(name, color):
                let sz: CGFloat = 20
                box.cornerRadius = sz / 2
                box.bounds = CGRect(x: 0, y: 0, width: sz, height: sz)
                if let img = NSImage(systemSymbolName: name, accessibilityDescription: nil)?
                    .withSymbolConfiguration(.init(pointSize: 10.5, weight: .semibold).applying(.init(paletteColors: [color]))),
                   let cg = img.cgImage(forProposedRect: nil, context: nil, hints: nil) {
                    let icon = CALayer()
                    icon.contents = cg
                    icon.contentsGravity = .center
                    icon.contentsScale = scale
                    icon.frame = CGRect(x: 0, y: 0, width: sz, height: sz)
                    box.addSublayer(icon)
                }
            }
            badges.addSublayer(box)
        }
        layoutBadges()
    }

    private func layoutBadges() {
        CATransaction.begin(); CATransaction.setDisableActions(true)
        for box in badges.sublayers ?? [] {
            let corner = box.value(forKey: "hkCorner") as? Int ?? 0
            let w = box.bounds.width, h = box.bounds.height
            switch corner {
            case 1: box.position = CGPoint(x: bounds.width - 6 - w / 2, y: 6 + h / 2)
            case 2: box.position = CGPoint(x: bounds.width - 6 - w / 2, y: bounds.height - 6 - h / 2)
            default: box.position = CGPoint(x: 6 + w / 2, y: 6 + h / 2)
            }
        }
        CATransaction.commit()
    }
}

@objc(HKTileItem)
final class TileItem: NSCollectionViewItem {
    static let id = NSUserInterfaceItemIdentifier("tile")
    override func loadView() { view = TileView(frame: .zero) }
    var tile: TileView { view as! TileView }
    override func prepareForReuse() { super.prepareForReuse(); tile.reset() }
}

/// 点击自己判（不要系统的选中逻辑），键盘交给外面的 GalleryView
// 应用名是中文，类的默认 ObjC 名带中文；NSCollectionView 初始化时会把类名转成 C 字符串，转不了就崩，所以起个英文名
@objc(HKGridCollectionView)
final class GridCollectionView: NSCollectionView {
    var onClick: ((Int, NSEvent) -> Void)?
    var onContext: ((Int, NSEvent) -> Void)?
    private var downIndex: Int?
    private var downPoint = NSPoint.zero

    override var acceptsFirstResponder: Bool { false }
    private func index(at event: NSEvent) -> Int? { indexPathForItem(at: convert(event.locationInWindow, from: nil))?.item }
    private func tile(_ i: Int?) -> TileView? { i.flatMap { item(at: IndexPath(item: $0, section: 0)) as? TileItem }?.tile }

    override func mouseDown(with event: NSEvent) {
        downIndex = index(at: event)
        downPoint = event.locationInWindow
        tile(downIndex)?.setPressed(true)
    }
    override func mouseDragged(with event: NSEvent) {
        if hypot(event.locationInWindow.x - downPoint.x, event.locationInWindow.y - downPoint.y) > 6 {
            tile(downIndex)?.setPressed(false)
            downIndex = nil
        }
    }
    override func mouseUp(with event: NSEvent) {
        tile(downIndex)?.setPressed(false)
        if let i = downIndex, i == index(at: event) {
            if tile(i)?.loadFailed == true {
                tile(i)?.retryLoad()
            } else {
                onClick?(i, event)
            }
        }
        downIndex = nil
    }
    override func rightMouseDown(with event: NSEvent) {
        if let i = index(at: event) { onContext?(i, event) }
    }
    // 看图软件里光标就是普通箭头（用户 2026-11-16：「鼠标移到上面还是有放大镜」）
    override func resetCursorRects() { addCursorRect(bounds, cursor: .arrow) }
}

// MARK: 搜索（照 Spotlight：居中一个大框，下面是最近搜过的）

final class SearchPanel: NSView, NSTextFieldDelegate {
    private final class SuggestRow: NSView {
        let tagItem: GalleryTagItem
        var selected = false { didSet { needsDisplay = true } }
        var onClick: (() -> Void)?
        private var hovering = false

        init(_ tagItem: GalleryTagItem) {
            self.tagItem = tagItem
            super.init(frame: .zero)
            setAccessibilityRole(.button)
            setAccessibilityLabel(tagItem.displayText)
        }
        required init?(coder: NSCoder) { fatalError() }
        override var isFlipped: Bool { true }

        override func updateTrackingAreas() {
            super.updateTrackingAreas()
            trackingAreas.forEach(removeTrackingArea)
            addTrackingArea(NSTrackingArea(rect: bounds, options: [.mouseEnteredAndExited, .activeInKeyWindow], owner: self))
        }
        override func mouseEntered(with event: NSEvent) { hovering = true; needsDisplay = true }
        override func mouseExited(with event: NSEvent) { hovering = false; needsDisplay = true }
        override func mouseUp(with event: NSEvent) {
            if bounds.contains(convert(event.locationInWindow, from: nil)) { onClick?() }
        }

        override func draw(_ dirtyRect: NSRect) {
            if selected || hovering {
                let path = NSBezierPath(roundedRect: bounds.insetBy(dx: 8, dy: 1), xRadius: 8, yRadius: 8)
                (selected ? GalleryTheme.pillActiveFill : GalleryTheme.pillHoverFill).setFill()
                path.fill()
            }
            let hashAttr: [NSAttributedString.Key: Any] = [.font: NSFont.systemFont(ofSize: 13, weight: .medium), .foregroundColor: GalleryTheme.textMuted]
            let nameAttr: [NSAttributedString.Key: Any] = [.font: NSFont.systemFont(ofSize: 13.5, weight: selected ? .semibold : .medium), .foregroundColor: GalleryTheme.textPrimary]
            let transAttr: [NSAttributedString.Key: Any] = [.font: NSFont.systemFont(ofSize: 12.5, weight: .regular), .foregroundColor: GalleryTheme.textSecondary]
            let hasTrans = !tagItem.translated.isEmpty && tagItem.translated.caseInsensitiveCompare(tagItem.name) != .orderedSame
            let transW: CGFloat = hasTrans ? min(220, ceil((tagItem.translated as NSString).size(withAttributes: transAttr).width) + 8) : 0
            let leftStr = NSMutableAttributedString(string: "# ", attributes: hashAttr)
            leftStr.append(NSAttributedString(string: tagItem.name, attributes: nameAttr))
            let para = NSMutableParagraphStyle()
            para.lineBreakMode = .byTruncatingTail
            leftStr.addAttribute(.paragraphStyle, value: para, range: NSRange(location: 0, length: leftStr.length))
            let leftMaxW = max(60, bounds.width - 40 - transW)
            leftStr.draw(in: NSRect(x: 20, y: (bounds.height - 18) / 2, width: leftMaxW, height: 18))
            if hasTrans {
                let rPara = NSMutableParagraphStyle()
                rPara.alignment = .right
                rPara.lineBreakMode = .byTruncatingTail
                var rAttr = transAttr
                rAttr[.paragraphStyle] = rPara
                (tagItem.translated as NSString).draw(in: NSRect(x: bounds.width - 20 - transW, y: (bounds.height - 17) / 2, width: transW, height: 17), withAttributes: rAttr)
            }
        }
    }

    private final class RecentChip: NSView {
        let query: String
        var onSelect: (() -> Void)?
        var onDelete: (() -> Void)?
        private var hovering = false
        private var hoveringDelete = false

        init(_ query: String) {
            self.query = query
            super.init(frame: .zero)
            setAccessibilityRole(.button)
            setAccessibilityLabel(query)
        }
        required init?(coder: NSCoder) { fatalError() }
        override var isFlipped: Bool { true }

        var fittingWidth: CGFloat {
            let tw = (query as NSString).size(withAttributes: [.font: NSFont.systemFont(ofSize: 12.5, weight: .medium)]).width
            return min(210, ceil(tw) + 36)
        }

        private var deleteRect: NSRect {
            NSRect(x: bounds.width - 22, y: (bounds.height - 18) / 2, width: 18, height: 18)
        }

        override func updateTrackingAreas() {
            super.updateTrackingAreas()
            trackingAreas.forEach(removeTrackingArea)
            addTrackingArea(NSTrackingArea(rect: bounds, options: [.mouseEnteredAndExited, .mouseMoved, .activeInKeyWindow], owner: self))
        }
        override func mouseEntered(with event: NSEvent) { hovering = true; needsDisplay = true }
        override func mouseMoved(with event: NSEvent) {
            let p = convert(event.locationInWindow, from: nil)
            let hd = deleteRect.contains(p)
            if hd != hoveringDelete { hoveringDelete = hd; needsDisplay = true }
        }
        override func mouseExited(with event: NSEvent) { hovering = false; hoveringDelete = false; needsDisplay = true }
        override func mouseUp(with event: NSEvent) {
            let p = convert(event.locationInWindow, from: nil)
            guard bounds.contains(p) else { return }
            if deleteRect.contains(p) {
                onDelete?()
            } else {
                onSelect?()
            }
        }

        override func draw(_ dirtyRect: NSRect) {
            let path = NSBezierPath(roundedRect: bounds.insetBy(dx: 0.5, dy: 0.5), xRadius: bounds.height / 2, yRadius: bounds.height / 2)
            (hovering ? GalleryTheme.chipHover : GalleryTheme.chipFill).setFill()
            path.fill()
            GalleryTheme.chipBorder.setStroke()
            path.lineWidth = 0.5
            path.stroke()

            let para = NSMutableParagraphStyle()
            para.lineBreakMode = .byTruncatingTail
            let attr: [NSAttributedString.Key: Any] = [
                .font: NSFont.systemFont(ofSize: 12.5, weight: .medium),
                .foregroundColor: GalleryTheme.textPrimary,
                .paragraphStyle: para,
            ]
            (query as NSString).draw(in: NSRect(x: 11, y: (bounds.height - 16) / 2, width: max(20, bounds.width - 33), height: 17), withAttributes: attr)

            let xColor = hoveringDelete ? GalleryTheme.textPrimary : GalleryTheme.textMuted.withAlphaComponent(hovering ? 0.9 : 0.55)
            if let img = NSImage(systemSymbolName: "xmark", accessibilityDescription: "删除记录")?
                .withSymbolConfiguration(.init(pointSize: 9, weight: .bold).applying(.init(paletteColors: [xColor]))) {
                let s = img.size
                let dr = deleteRect
                img.draw(in: NSRect(x: dr.midX - s.width / 2, y: dr.midY - s.height / 2, width: s.width, height: s.height))
            }
        }
    }

    var onSubmit: ((String, Bool) -> Void)?
    var onDeleteRecent: ((String) -> Void)?
    var onCancel: (() -> Void)?
    private let source: String
    private let glass = GlassCapsule(radius: 18)
    private let searchIcon = NSImageView()
    private let field = NSTextField()
    private lazy var clearBtn = BarButton("清空", symbol: "xmark.circle.fill") { [weak self] in self?.clearField() }
    private let divider = NSView()
    private let recentsHeader = NSTextField(labelWithString: "最近搜索")
    private var recentChips: [RecentChip] = []
    private var suggestRows: [SuggestRow] = []
    private var suggestions: [GalleryTagItem] = []
    private var selectedSuggest: Int?
    private var suggestWork: DispatchWorkItem?
    private var suggestTask: Task<Void, Never>?
    private var suggestGen = 0
    private var recents: [String]
    private let placeholderText: String

    init(source: String, placeholder: String, text: String, recents: [String]) {
        self.source = source
        self.placeholderText = placeholder
        self.recents = Array(recents.prefix(12))
        super.init(frame: .zero)
        wantsLayer = true
        addSubview(glass)

        searchIcon.imageScaling = .scaleProportionallyDown
        glass.addSubview(searchIcon)

        field.isBordered = false
        field.drawsBackground = false
        field.focusRingType = .none
        field.font = .systemFont(ofSize: 20, weight: .regular)
        field.stringValue = text
        field.delegate = self
        field.cell?.usesSingleLineMode = true
        field.cell?.isScrollable = true
        glass.addSubview(field)

        clearBtn.isHidden = text.isEmpty
        glass.addSubview(clearBtn)

        divider.wantsLayer = true
        divider.isHidden = true
        glass.addSubview(divider)

        recentsHeader.font = .systemFont(ofSize: 11, weight: .semibold)
        recentsHeader.isHidden = true
        glass.addSubview(recentsHeader)

        rebuildRecentChips()
        applyTheme()
    }
    deinit {
        suggestWork?.cancel()
        suggestTask?.cancel()
    }

    private func rebuildRecentChips() {
        recentChips.forEach { $0.removeFromSuperview() }
        recentChips = recents.map { r in
            let chip = RecentChip(r)
            chip.onSelect = { [weak self] in self?.onSubmit?(r, false) }
            chip.onDelete = { [weak self] in
                guard let self else { return }
                self.recents.removeAll { $0 == r }
                self.onDeleteRecent?(r)
                self.rebuildRecentChips()
                self.needsLayout = true
                self.layoutSubtreeIfNeeded()
            }
            glass.addSubview(chip)
            return chip
        }
    }

    private func clearField() {
        field.stringValue = ""
        clearBtn.isHidden = true
        setSuggestions([])
        focus()
    }

    func applyTheme() {
        layer?.backgroundColor = GalleryTheme.searchBackdrop.cgColor
        glass.applyTheme()
        searchIcon.image = NSImage(systemSymbolName: "magnifyingglass", accessibilityDescription: "搜索")?
            .withSymbolConfiguration(.init(pointSize: 16, weight: .medium).applying(.init(paletteColors: [GalleryTheme.textMuted])))
        clearBtn.tint = GalleryTheme.textMuted
        clearBtn.needsDisplay = true
        divider.layer?.backgroundColor = GalleryTheme.detailDivider.cgColor
        recentsHeader.textColor = GalleryTheme.textMuted
        field.textColor = GalleryTheme.textPrimary
        field.appearance = GalleryTheme.appearance
        field.placeholderAttributedString = NSAttributedString(string: placeholderText, attributes: [
            .font: NSFont.systemFont(ofSize: 20, weight: .regular), .foregroundColor: GalleryTheme.textMuted])
        for c in recentChips { c.needsDisplay = true }
        for s in suggestRows { s.needsDisplay = true }
    }
    required init?(coder: NSCoder) { fatalError() }
    override var isFlipped: Bool { true }
    override var mouseDownCanMoveWindow: Bool { false }

    override func layout() {
        super.layout()
        let w = min(620, bounds.width - 48)
        let hasSuggest = !suggestRows.isEmpty
        let hasRecents = !hasSuggest && !recentChips.isEmpty
        let suggestH: CGFloat = hasSuggest ? CGFloat(suggestRows.count) * 34 + 12 : 0

        var recentsH: CGFloat = 0
        if hasRecents {
            var cx: CGFloat = 18
            var cy: CGFloat = 86
            let chipH: CGFloat = 26
            let gapX: CGFloat = 6, gapY: CGFloat = 6
            let maxRowY: CGFloat = 86 + (chipH + gapY) * 2
            for chip in recentChips {
                let bw = min(chip.fittingWidth, w - 36)
                if cx > 18, cx + bw > w - 18 {
                    cx = 18
                    cy += chipH + gapY
                }
                if cy > maxRowY {
                    chip.isHidden = true
                    continue
                }
                chip.isHidden = false
                chip.frame = NSRect(x: cx, y: cy, width: bw, height: chipH)
                cx += bw + gapX
            }
            let lastVisibleMaxY = recentChips.filter { !$0.isHidden }.map(\.frame.maxY).max() ?? 86
            recentsH = (lastVisibleMaxY - 56) + 14
        } else {
            recentChips.forEach { $0.isHidden = true }
        }

        let h: CGFloat = 56 + (hasSuggest ? suggestH : (hasRecents ? recentsH : 0))
        glass.frame = NSRect(x: (bounds.width - w) / 2, y: max(84, bounds.height * 0.16), width: w, height: h)
        searchIcon.frame = NSRect(x: 18, y: 17, width: 22, height: 22)
        clearBtn.isHidden = field.stringValue.isEmpty
        clearBtn.frame = NSRect(x: w - 42, y: 14, width: 28, height: 28)
        let fieldRightPad: CGFloat = clearBtn.isHidden ? 20 : 48
        field.frame = NSRect(x: 48, y: 14, width: max(80, w - 48 - fieldRightPad), height: 28)
        divider.isHidden = !hasSuggest && !hasRecents
        divider.frame = NSRect(x: 16, y: 55.5, width: w - 32, height: 0.5)
        recentsHeader.isHidden = !hasRecents
        if hasRecents {
            recentsHeader.sizeToFit()
            recentsHeader.frame = NSRect(x: 18, y: 65, width: w - 36, height: 14)
        }
        for (i, r) in suggestRows.enumerated() {
            r.frame = NSRect(x: 0, y: 60 + CGFloat(i) * 34, width: w, height: 34)
        }
    }

    func focus() {
        window?.makeFirstResponder(field)
        if !field.stringValue.isEmpty, let editor = field.currentEditor() {
            editor.selectAll(nil)
        }
    }

    private func setSuggestions(_ list: [GalleryTagItem]) {
        suggestions = Array(list.prefix(8))
        selectedSuggest = nil
        suggestRows.forEach { $0.removeFromSuperview() }
        suggestRows = suggestions.map { item in
            let row = SuggestRow(item)
            row.onClick = { [weak self] in self?.onSubmit?(item.name, true) }
            glass.addSubview(row)
            return row
        }
        needsLayout = true
        layoutSubtreeIfNeeded()
    }

    private func updateSelection() {
        for (i, r) in suggestRows.enumerated() { r.selected = (selectedSuggest == i) }
    }

    func controlTextDidChange(_ obj: Notification) {
        clearBtn.isHidden = field.stringValue.isEmpty
        needsLayout = true
        guard source == "pixiv" else { return }
        if let tv = field.currentEditor() as? NSTextView, tv.hasMarkedText() { return }
        scheduleSuggest(field.stringValue)
    }

    private func scheduleSuggest(_ raw: String) {
        suggestWork?.cancel()
        suggestTask?.cancel()
        let q = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !q.isEmpty else {
            suggestGen += 1
            if !suggestions.isEmpty { setSuggestions([]) }
            return
        }
        suggestGen += 1
        let g = suggestGen
        let work = DispatchWorkItem { [weak self] in
            guard let self, self.suggestGen == g else { return }
            let path = "/api/gallery/feed?" + GalleryAPI.qs([("source", "pixiv"), ("feed", "suggest"), ("q", q)])
            self.suggestTask = Task { @MainActor [weak self] in
                guard let out = try? await GalleryAPI.shared.json(path), let self, self.suggestGen == g else { return }
                let rawList = out["tags"] as? [[String: Any]] ?? []
                let parsed: [GalleryTagItem] = rawList.compactMap { d in
                    guard let name = (d["name"] as? String)?.trimmingCharacters(in: .whitespacesAndNewlines), !name.isEmpty else { return nil }
                    let trans = (d["translated"] as? String ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
                    return GalleryTagItem(name: name, translated: trans)
                }
                self.setSuggestions(parsed)
            }
        }
        suggestWork = work
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.22, execute: work)
    }

    func control(_ control: NSControl, textView: NSTextView, doCommandBy selector: Selector) -> Bool {
        if textView.hasMarkedText() { return false }
        if selector == #selector(NSResponder.moveDown(_:)), !suggestions.isEmpty {
            selectedSuggest = selectedSuggest.map { ($0 + 1) % suggestions.count } ?? 0
            updateSelection()
            return true
        }
        if selector == #selector(NSResponder.moveUp(_:)), !suggestions.isEmpty {
            selectedSuggest = selectedSuggest.map { ($0 - 1 + suggestions.count) % suggestions.count } ?? (suggestions.count - 1)
            updateSelection()
            return true
        }
        if selector == #selector(NSResponder.insertNewline(_:)) {
            if let idx = selectedSuggest, idx >= 0, idx < suggestions.count {
                onSubmit?(suggestions[idx].name, true)
                return true
            }
            let q = field.stringValue.trimmingCharacters(in: .whitespacesAndNewlines)
            if !q.isEmpty { onSubmit?(q, false) }
            return true
        }
        if selector == #selector(NSResponder.cancelOperation(_:)) { onCancel?(); return true }
        return false
    }
    override func mouseDown(with event: NSEvent) {
        if !glass.frame.contains(convert(event.locationInWindow, from: nil)) { onCancel?() }
    }
}

// MARK: 看图顶栏配置与整页

struct GalleryTopbarNavItem: Equatable {
    let id: String
    let label: String
    let symbol: String
    let group: String
    let unread: Bool
}

enum GalleryChromeMode: Equatable {
    /// 嵌入箱庭 Mac 旧壳：保留箱庭导航顶栏与跨模块跳板
    case embeddedShell
    /// 独立「看图」macOS App：使用看图自己的精简顶栏，无箱庭导航依赖
    case standalone
}

final class GalleryView: NSView, NSCollectionViewDelegate, NSCollectionViewPrefetching {
    let chromeMode: GalleryChromeMode
    private final class StandaloneDragBar: NSView {
        weak var scrollTarget: NSScrollView?
        override var isFlipped: Bool { true }
        override var mouseDownCanMoveWindow: Bool { true }
        override func mouseDown(with event: NSEvent) {
            if event.clickCount == 2 { window?.performZoom(nil) }
            else { window?.performDrag(with: event) }
        }
        override func scrollWheel(with event: NSEvent) {
            scrollTarget?.scrollWheel(with: event)
        }
    }

    var leadingSafeInset: CGFloat = 0 {
        didSet {
            if oldValue != leadingSafeInset {
                layoutTopbar()
                layoutBar()
                viewer?.leadingSafeInset = leadingSafeInset
            }
        }
    }
    var onClose: (() -> Void)?
    var onToggleFullscreen: (() -> Void)?
    /// 独立端专用回调：本机漫画占位窗口（M3）与账号登录占位（M2）
    var onOpenManga: (() -> Void)?
    var onOpenAuth: (() -> Void)?
    /// 嵌入旧壳时的一体化顶栏回调（独立端不使用）
    var onSwitchPosture: ((String) -> Void)?
    var onStepPosture: ((Int) -> Void)?
    var onSummonChat: (() -> Void)?
    var onOpenLaunchpad: (() -> Void)?
    var onOpenCellar: (() -> Void)?
    var onToggleAppearance: (() -> Void)?
    var onOpenAtelier: (() -> Void)?
    var onOpenGlobalSettings: (() -> Void)?
    /// 他现在在看什么：外壳转给网页那边的代理，虹夏的看图会话和「所在页面」都靠它
    var onState: (([String: Any], String) -> Void)?
    /// 设成壁纸：交给宿主处理
    var onWallpaper: ((String) -> Void)?
    /// 设为所有显示器壁纸（独立端多屏场景）
    var onWallpaperAllScreens: ((String) -> Void)?
    /// 设成壁纸（带 60 分钟直链过期回退地址）
    var onWallpaperWithFallback: ((String, String) -> Void)?
    var onWallpaperAllScreensWithFallback: ((String, String) -> Void)?
    /// 从箱庭网页读取早期壁纸目录与 7 大主题（旧壳注入；独立端可留空走接口兜底）
    var onLoadWallCatalog: ((@escaping ([(id: String, label: String)], [[String: Any]]) -> Void) -> Void)?
    private var viewingIndex: Int?
    private var reportQueued = false
    private var isClosed = false
    var topInset: CGFloat { didSet { if oldValue != topInset { relayoutChrome() } } }

    private let scroll = NSScrollView()
    private let grid = GridCollectionView()
    private let masonry = MasonryLayout()
    private let topScrim = PassthroughView()
    private let scrimGradient = CAGradientLayer()
    private let standaloneDragBar = StandaloneDragBar()
    private let topbar = PassthroughView()
    private let bar = PassthroughView()
    private let status = NSTextField(labelWithString: "")
    private let spinner = NSProgressIndicator()
    private var viewer: GalleryViewer?
    private var search: SearchPanel?
    private var confirmBar: InlineConfirmBar?
    private var activePopover: NSPopover?
    private var toastView: GlassCapsule?
    private var selectionBar: GlassCapsule?
    private var selectionLabel: NSTextField?
    private var multiSelectMode = false
    private var selectedKeys = Set<String>()
    private var lastMultiSelectIndex: Int?
    private var prefetchTasks: [IndexPath: Task<Void, Never>] = [:]
    private var mineDirectFetchedAt: Date?
    private static let mineDirectRefreshInterval: TimeInterval = 45 * 60
    private var undoTrashStack: [(item: GalleryItem, index: Int)] = []
    private var primaryTabs: [GalleryTopbarNavItem] = []
    private var moreTabs: [GalleryTopbarNavItem] = []
    private var topbarNavItems: [(button: TopbarIconButton, groupStart: Bool)] = []
    private var topbarRightButtons: [TopbarIconButton] = []
    private var standaloneAuthBtn: BarButton?
    private var standaloneAppearanceBtn: BarButton?
    private var appearanceBtn: TopbarIconButton?

    private static let sources: [(id: String, label: String)] = [("mine", "我的图"), ("pixiv", "pixiv"), ("pinterest", "拼趣")]
    private static let mineCats: [(String, String)] = [("all", "全部"), ("walls", "壁纸"), ("works", "画作"), ("song_art", "曲绘")]
    private static let pixivCats: [(String, String)] = [("recommended", "推荐"), ("follow", "关注"), ("ranking", "排行"), ("ugoira", "动图"),
                                                        ("r18", "R18"), ("manga", "漫画"), ("bookmarks", "收藏")]
    private static let rankSub: [(String, String)] = [("day", "日榜"), ("week", "周榜"), ("month", "月榜"), ("rookie", "新人"), ("day_manga", "漫画"),
                                                      ("day_male", "男性"), ("day_female", "女性"), ("week_original", "原创")]
    private static let r18Sub: [(String, String)] = [("recommended", "推荐"), ("day_r18", "日榜"), ("week_r18", "周榜"), ("day_male_r18", "男性"),
                                                     ("day_female_r18", "女性"), ("week_r18g", "R18G")]
    private static let authorSub: [(String, String)] = [("all", "全部"), ("illust", "插画"), ("manga", "漫画")]

    private struct FeedSnapshot {
        var source: String
        var cat: String
        var subMode: [String: String]
        var query: String
        var searchOpts: [String: String]
        var authorMeta: GalleryAuthorInfo?
        var authorMode: String
        var items: [GalleryItem]
        var seen: Set<String>
        var next: String
        var exhausted: Bool
        var emptyPages: Int
        var scrollY: CGFloat
        var selected: Int?
    }

    private var source: String
    private var cat: [String: String] = ["pixiv": "recommended", "pinterest": "home", "mine": "all"]
    private var subMode: [String: String] = ["ranking": "day", "r18": "recommended"]
    private var query: [String: String] = [:]
    private var authorMeta: GalleryAuthorInfo?
    private var authorMode = "all"
    private var authorFollowPending = false
    private var feedStack: [FeedSnapshot] = []
    /// pixiv 搜索的筛选（和网页版同一套取值）
    private var trashed = Set<String>()     // 我的图里删掉的：「种类:键」
    private var wallThemes: [(id: String, label: String)] = GalleryMineOrganizer.defaultThemes
    private var rawWalls: [[String: Any]] = []
    private var galleryURLs: [String: String] = [:]
    private var galleryDirectURLs: [String: String] = [:]
    private var mineWorks: [GalleryItem] = []
    private var mineDrawings: [GalleryItem] = []
    private var mineFeaturedSongArt: [GalleryItem] = []
    private var mineCatalogLoaded = false
    private var mineWorksLoaded = false
    private var mineFeaturedLoaded = false
    private var wallTheme = ""
    private var shuffleSeed: UInt32 = 0
    private var mineSongArtNext: Int?
    private var mineSongArtTotal = 0
    private var searchOpts: [String: String] = ["target": "tag", "sort": "popular_desc", "since": "", "min_bm": "", "no_ai": ""]
    private var boards: [(id: String, name: String)] = []
    private var prefs = GalleryPrefs()
    private var items: [GalleryItem] = []
    private var seen = Set<String>()
    private var next = ""
    private var exhausted = false
    private var loading = false
    private var gen = 0
    private var emptyPages = 0
    private var selected: Int?
    private var gridSource: NSCollectionViewDiffableDataSource<Int, String>!
    private var showRing = false      // 选框只在用键盘挑图时显示，鼠标点开的不留框
    private var columnsOverride: Int
    private var barHidden = false
    private var lastScrollY: CGFloat = 0
    private var pinch: CGFloat = 0
    private var spaceDownAt: TimeInterval = 0
    private var spaceQuick = false

    init(topInset: CGFloat, chromeMode: GalleryChromeMode = .embeddedShell) {
        self.chromeMode = chromeMode
        self.topInset = topInset
        let d = UserDefaults.standard
        let saved = d.string(forKey: "galleryNativeSource") ?? "pixiv"
        source = ["mine", "pixiv", "pinterest"].contains(saved) ? saved : "pixiv"
        columnsOverride = d.integer(forKey: "galleryNativeColumns")
        super.init(frame: .zero)
        wantsLayer = true
        layer?.backgroundColor = GalleryTheme.ink.cgColor

        grid.collectionViewLayout = masonry
        // 增删格子交给系统的差量数据源（KeiPix 的网格也是这么做的），自己不再算插入位置
        gridSource = NSCollectionViewDiffableDataSource<Int, String>(collectionView: grid) { [weak self] cv, indexPath, _ in
            let cell = cv.makeItem(withIdentifier: TileItem.id, for: indexPath)
            if let self, let tile = cell as? TileItem, indexPath.item < self.items.count {
                let it = self.items[indexPath.item]
                tile.tile.configure(it, prefs: self.prefs, widthPt: self.masonry.columnWidth, scale: self.window?.backingScaleFactor ?? 2)
                tile.tile.selectedRing = self.showRing && indexPath.item == self.selected
                tile.tile.inMultiSelect = self.multiSelectMode
                tile.tile.multiSelected = self.multiSelectMode && self.selectedKeys.contains(it.key)
                tile.tile.alphaValue = indexPath.item == self.viewer?.hiddenIndex ? 0 : 1
            }
            return cell
        }
        grid.delegate = self
        grid.prefetchDataSource = self
        grid.isSelectable = false
        grid.backgroundColors = [.clear]
        grid.register(TileItem.self, forItemWithIdentifier: TileItem.id)
        grid.onClick = { [weak self] i, event in
            guard let self else { return }
            self.showRing = false
            self.takeFocus()
            if self.multiSelectMode || event.modifierFlags.contains(.command) {
                self.toggleMultiSelect(at: i, extendRange: event.modifierFlags.contains(.shift))
            } else {
                self.openViewer(at: i, quick: false)
            }
        }
        grid.onContext = { [weak self] i, e in self?.contextMenu(for: i, event: e) }
        scroll.documentView = grid
        scroll.drawsBackground = false
        scroll.hasVerticalScroller = true
        scroll.scrollerStyle = .overlay
        scroll.autohidesScrollers = true
        scroll.automaticallyAdjustsContentInsets = false
        scroll.appearance = GalleryTheme.appearance
        scroll.contentView.postsBoundsChangedNotifications = true
        NotificationCenter.default.addObserver(self, selector: #selector(didScroll), name: NSView.boundsDidChangeNotification, object: scroll.contentView)
        addSubview(scroll)

        status.font = .systemFont(ofSize: 14, weight: .medium)
        status.textColor = GalleryTheme.textSecondary
        status.alignment = .center
        status.maximumNumberOfLines = 3
        status.isHidden = true
        addSubview(status)
        retryBtn.onClick = { [weak self] in self?.retryTapped() }
        addSubview(retryBtn)
        spinner.style = .spinning
        spinner.controlSize = .small
        spinner.appearance = GalleryTheme.appearance
        spinner.isDisplayedWhenStopped = false
        addSubview(spinner)

        topScrim.wantsLayer = true
        scrimGradient.startPoint = CGPoint(x: 0.5, y: 0)
        scrimGradient.endPoint = CGPoint(x: 0.5, y: 1)
        scrimGradient.colors = [GalleryTheme.scrimTop.cgColor, GalleryTheme.scrimBottom.cgColor]
        scrimGradient.actions = ["bounds": NSNull(), "position": NSNull(), "colors": NSNull()]
        topScrim.layer?.addSublayer(scrimGradient)
        addSubview(topScrim)
        standaloneDragBar.scrollTarget = scroll
        standaloneDragBar.isHidden = (chromeMode != .standalone)
        addSubview(standaloneDragBar)
        addSubview(topbar)
        addSubview(bar)
        rebuildTopbar()
        rebuildBar()
        if chromeMode == .standalone {
            registerForDraggedTypes([.fileURL])
        }
    }

    override func draggingEntered(_ sender: NSDraggingInfo) -> NSDragOperation {
        guard chromeMode == .standalone,
              !extractDraggedImageURLs(from: sender).isEmpty else {
            return []
        }
        return .copy
    }

    override func performDragOperation(_ sender: NSDraggingInfo) -> Bool {
        guard chromeMode == .standalone else { return false }
        let urls = extractDraggedImageURLs(from: sender)
        guard !urls.isEmpty else { return false }
        openLocalImageURLs(urls)
        return true
    }

    private func extractDraggedImageURLs(from info: NSDraggingInfo) -> [URL] {
        let supportedExts: Set<String> = ["png", "jpg", "jpeg", "webp", "heic", "heif", "gif", "bmp", "tif", "tiff", "avif"]
        let options: [NSPasteboard.ReadingOptionKey: Any] = [.urlReadingFileURLsOnly: true]
        guard let rawURLs = info.draggingPasteboard.readObjects(forClasses: [NSURL.self], options: options) as? [URL] else {
            return []
        }
        var collected: [URL] = []
        let fm = FileManager.default
        for url in rawURLs {
            var isDir: ObjCBool = false
            if fm.fileExists(atPath: url.path, isDirectory: &isDir), isDir.boolValue {
                if let entries = try? fm.contentsOfDirectory(at: url, includingPropertiesForKeys: nil, options: [.skipsHiddenFiles]) {
                    let imgs = entries
                        .filter { supportedExts.contains($0.pathExtension.lowercased()) }
                        .sorted { $0.lastPathComponent.localizedStandardCompare($1.lastPathComponent) == .orderedAscending }
                    collected.append(contentsOf: imgs)
                }
            } else if supportedExts.contains(url.pathExtension.lowercased()) {
                collected.append(url)
            }
        }
        return collected
    }

    /// 现场跟随箱庭浅色 / 画境深色外观，不关看图、不闪屏
    func setAppearance(light: Bool) {
        guard GalleryTheme.isLight != light || layer?.backgroundColor != GalleryTheme.ink.cgColor else { return }
        GalleryTheme.isLight = light
        layer?.backgroundColor = GalleryTheme.ink.cgColor
        scroll.appearance = GalleryTheme.appearance
        spinner.appearance = GalleryTheme.appearance
        status.textColor = GalleryTheme.textSecondary
        retryBtn.needsDisplay = true
        scrimGradient.colors = [GalleryTheme.scrimTop.cgColor, GalleryTheme.scrimBottom.cgColor]
        appearanceBtn?.symbol = light ? "moon" : "sun.max"
        appearanceBtn?.toolTip = light ? "切换到画境深色（⌘⇧L）" : "切换到现代浅色（⌘⇧L）"
        standaloneAppearanceBtn?.symbol = light ? "moon" : "sun.max"
        standaloneAppearanceBtn?.toolTip = light ? "切换到画境深色（⌘⇧L）" : "切换到现代浅色（⌘⇧L）"
        standaloneAppearanceBtn?.needsDisplay = true
        standaloneAuthBtn?.needsDisplay = true
        for item in topbarNavItems { item.button.needsDisplay = true }
        for b in topbarRightButtons { b.needsDisplay = true }
        for row in barRows {
            row.capsule.applyTheme()
            for b in row.buttons { b.needsDisplay = true }
        }
        for ip in grid.indexPathsForVisibleItems() {
            (grid.item(at: ip) as? TileItem)?.tile.applyTheme()
        }
        search?.applyTheme()
        confirmBar?.applyTheme()
        if let vc = activePopover?.contentViewController as? GalleryPopoverContentController {
            vc.rebuild()
        }
        if let tv = toastView {
            tv.applyTheme()
            for sub in tv.subviews.compactMap({ $0 as? NSTextField }) { sub.textColor = GalleryTheme.textPrimary }
            for sub in tv.subviews.compactMap({ $0 as? BarButton }) { sub.needsDisplay = true }
        }
        if let sb = selectionBar {
            sb.applyTheme()
            selectionLabel?.textColor = GalleryTheme.textPrimary
            for sub in sb.subviews.compactMap({ $0 as? BarButton }) { sub.needsDisplay = true }
        }
        viewer?.applyTheme()
    }

    func updateTopbarNav(primary: [GalleryTopbarNavItem], more: [GalleryTopbarNavItem]) {
        guard chromeMode == .embeddedShell else { return }
        guard primary != primaryTabs || more != moreTabs else { return }
        primaryTabs = primary
        moreTabs = more
        rebuildTopbar()
    }

    func refreshAuthBadge() {
        guard chromeMode == .standalone else { return }
        if let provider = GalleryAPI.shared.authProvider {
            let status = provider.status
            standaloneAuthBtn?.symbol = status.isAuthenticated ? "person.crop.circle.fill" : "person.crop.circle"
            standaloneAuthBtn?.showDot = !status.isAuthenticated
            let account = provider.accountDisplayName.map { "（\($0)）" } ?? ""
            standaloneAuthBtn?.toolTip = status.detailMessage + account
            standaloneAuthBtn?.needsDisplay = true
        }
    }

    /// 独立端在完成登录或退出登录后同步刷新顶栏与图库列表。
    func handleAuthStatusChanged() {
        guard chromeMode == .standalone else { return }
        refreshAuthBadge()
        if let provider = GalleryAPI.shared.authProvider, provider.status.isAuthenticated {
            mineCatalogLoaded = false
            mineWorksLoaded = false
            mineFeaturedLoaded = false
            start()
        } else {
            gen += 1
            loading = false
            exhausted = true
            items = []
            seen = []
            next = ""
            mineSongArtNext = nil
            selected = nil
            masonry.aspects = []
            applyGridSnapshot()
            let msg = GalleryAPI.shared.authProvider?.status.detailMessage ?? GalleryAuthStatus.unauthenticated.detailMessage
            setStatus(msg, busy: false, canRetry: true, actionTitle: "登录箱庭")
        }
    }

    func openSearchFromMenu() {
        if viewer != nil { viewer?.closeSync() }
        openSearch()
    }

    func switchSourceFromMenu(_ id: String) {
        guard ["mine", "pixiv", "pinterest"].contains(id) else { return }
        if viewer != nil { viewer?.closeSync() }
        switchSource(id)
    }
    required init?(coder: NSCoder) { fatalError() }
    deinit { NotificationCenter.default.removeObserver(self) }

    override var isFlipped: Bool { true }
    override var acceptsFirstResponder: Bool { true }

    // MARK: 打开

    /// 加到窗口上之后调：拿偏好、拿第一页
    func start() {
        if chromeMode == .standalone, let provider = GalleryAPI.shared.authProvider, !provider.status.isAuthenticated {
            applyColumns(animated: false)
            rebuildBar()
            refreshAuthBadge()
            setStatus(provider.status.detailMessage, busy: false, canRetry: true, actionTitle: "登录箱庭")
            return
        }
        Task { @MainActor [weak self] in
            do {
                let out = try await GalleryAPI.shared.json("/api/gallery/prefs")
                if let p = out["prefs"] as? [String: Any] {
                    self?.prefs = GalleryPrefs(p)
                }
            } catch {
                self?.toast("画廊偏好读取失败：\(error.localizedDescription)")
            }
            guard let self else { return }
            if !self.prefs.showSensitive, self.cat["pixiv"] == "r18" { self.cat["pixiv"] = "recommended" }
            self.applyColumns(animated: false)
            self.rebuildBar()
            self.reload()
            do {
                let out = try await GalleryAPI.shared.json("/api/gallery/feed?source=pinterest&feed=boards")
                if let list = out["boards"] as? [[String: Any]] {
                    self.boards = list.compactMap { b in (b["id"] as? String).map { ($0, b["name"] as? String ?? "画板") } }
                    if self.source == "pinterest" { self.rebuildBar() }
                }
            } catch {
                if self.source == "pinterest" {
                    self.toast("Pinterest 画板读取失败：\(error.localizedDescription)")
                }
            }
        }
    }

    // MARK: 排版

    override func layout() {
        super.layout()
        scroll.frame = bounds
        viewer?.frame = bounds
        search?.frame = bounds
        confirmBar?.frame = bounds
        status.frame = NSRect(x: 40, y: bounds.height * 0.44, width: bounds.width - 80, height: 60)
        let rw = max(108, retryBtn.fittingWidth)
        retryBtn.frame = NSRect(x: (bounds.width - rw) / 2, y: status.frame.maxY + 6, width: rw, height: 34)
        spinner.frame = NSRect(x: bounds.midX - 8, y: bounds.height * 0.44 - 30, width: 16, height: 16)
        applyColumns(animated: false)
        layoutTopbar()
        layoutBar()
        layoutSelectionBar()
        layoutToast()
    }

    private func relayoutChrome() {
        masonry.topPad = contentTop
        masonry.invalidateLayout()
        layoutTopbar()
        layoutBar()
        viewer?.topInset = topInset
        viewer?.leadingSafeInset = leadingSafeInset
    }

    /// 第一排图从哪儿开始：独立端压缩为单层悬浮顶栏（释放 >110pt 垂直画幅）；旧壳保留双行一体化顶栏。
    private var contentTop: CGFloat {
        if chromeMode == .standalone {
            return topInset + 52 + (subs().isEmpty ? 0 : 40)
        }
        return topInset + 92 + (subs().isEmpty ? 0 : 44)
    }

    private var autoColumns: Int { min(8, max(2, Int((bounds.width / 250).rounded()))) }
    private var columns: Int { columnsOverride > 0 ? columnsOverride : (prefs.columns > 0 ? prefs.columns : autoColumns) }

    private func applyColumns(animated: Bool) {
        let n = min(10, max(2, columns))
        masonry.topPad = contentTop
        guard masonry.columns != n else { return }
        // 换列数后原来在最上面的那张还在眼前
        let anchor = firstVisibleIndex()
        masonry.columns = n
        if animated {
            NSAnimationContext.runAnimationGroup { ctx in
                ctx.duration = GalleryMotion.move
                ctx.timingFunction = GalleryMotion.ease
                ctx.allowsImplicitAnimation = true
                self.masonry.invalidateLayout()
                self.grid.layoutSubtreeIfNeeded()
            }
        } else {
            masonry.invalidateLayout()
        }
        if let anchor { DispatchQueue.main.async { [weak self] in self?.bring(anchor, toTop: true) } }
        refreshVisibleTiles()
    }

    private func setColumns(_ n: Int) {
        columnsOverride = min(10, max(2, n))
        UserDefaults.standard.set(columnsOverride, forKey: "galleryNativeColumns")
        applyColumns(animated: true)
        reportState()
    }

    private func firstVisibleIndex() -> Int? {
        var vis = scroll.documentVisibleRect
        vis.origin.y += contentTop
        vis.size.height = max(0, vis.size.height - contentTop)
        return masonry.frames.firstIndex { $0.intersects(vis) }
    }

    private func bring(_ index: Int, toTop: Bool = false) {
        guard index < masonry.frames.count else { return }
        grid.layoutSubtreeIfNeeded()
        let f = masonry.frames[index]
        let vis = scroll.documentVisibleRect
        var y = vis.minY
        if toTop { y = f.minY - contentTop }
        else if f.minY < vis.minY + contentTop { y = f.minY - contentTop - 8 }
        else if f.maxY > vis.maxY - 12 { y = f.maxY - vis.height + 12 }
        else { return }
        let maxY = max(0, grid.frame.height - vis.height)
        scroll.contentView.scroll(to: NSPoint(x: 0, y: min(maxY, max(0, y))))
        scroll.reflectScrolledClipView(scroll.contentView)
    }

    private func refreshVisibleTiles() {
        let scale = window?.backingScaleFactor ?? 2
        for ip in grid.indexPathsForVisibleItems() where ip.item < items.count {
            (grid.item(at: ip) as? TileItem)?.tile.configure(items[ip.item], prefs: prefs, widthPt: masonry.columnWidth, scale: scale)
        }
    }

    // MARK: 箱庭一体化顶栏（Row 0）与看图悬浮工具条（Row 1）

    private var barRows: [(capsule: GlassCapsule, buttons: [BarButton], row: Int, side: Int)] = []
    private var catGroupIndex: Int?

    private func rebuildTopbar() {
        topbar.subviews.forEach { $0.removeFromSuperview() }
        topbarNavItems = []
        topbarRightButtons = []
        appearanceBtn = nil

        if chromeMode == .standalone {
            topbar.isHidden = true
            layoutTopbar()
            return
        }
        topbar.isHidden = false

        var prevGroup = ""
        for tab in primaryTabs {
            let groupStart = !prevGroup.isEmpty && !tab.group.isEmpty && tab.group != prevGroup
            if !tab.group.isEmpty { prevGroup = tab.group }
            let btn = TopbarIconButton(
                id: tab.id,
                title: tab.label,
                symbol: tab.symbol,
                tip: tab.label
            ) { [weak self] in
                guard let self else { return }
                if tab.id == "gallery" {
                    self.bring(0, toTop: true)
                } else {
                    self.onSwitchPosture?(tab.id)
                }
            }
            btn.isOn = (tab.id == "gallery")
            btn.unread = tab.unread
            topbar.addSubview(btn)
            topbarNavItems.append((btn, groupStart))
        }
        let launchBtn = TopbarIconButton(
            id: "launchpad",
            title: "启动台",
            symbol: "square.grid.2x2",
            tip: "启动台（按 0）"
        ) { [weak self] in self?.onOpenLaunchpad?() }
        topbar.addSubview(launchBtn)
        topbarNavItems.append((launchBtn, true))

        let chatBtn = TopbarIconButton(
            id: "chat",
            title: "说话",
            symbol: "bubble.left",
            tip: "和虹夏说话（⌘K）"
        ) { [weak self] in self?.onSummonChat?() }
        let cellarBtn = TopbarIconButton(
            id: "cellar",
            title: "全局搜索",
            symbol: "magnifyingglass",
            tip: "全局搜索（⌘/）"
        ) { [weak self] in self?.onOpenCellar?() }
        let appBtn = TopbarIconButton(
            id: "appearance",
            title: "外观",
            symbol: GalleryTheme.isLight ? "moon" : "sun.max",
            tip: GalleryTheme.isLight ? "切换到画境深色（⌘⇧L）" : "切换到现代浅色（⌘⇧L）"
        ) { [weak self] in self?.onToggleAppearance?() }
        appearanceBtn = appBtn
        let fullBtn = TopbarIconButton(
            id: "fullscreen",
            title: "全屏",
            symbol: "arrow.up.left.and.arrow.down.right",
            tip: "切换全屏（⌃⌘F）"
        ) { [weak self] in self?.onToggleFullscreen?() }
        let settingsBtn = TopbarIconButton(
            id: "global_settings",
            title: "箱庭设置",
            symbol: "gearshape",
            tip: "箱庭设置"
        ) { [weak self] in self?.onOpenGlobalSettings?() }

        topbarRightButtons = [chatBtn, cellarBtn, appBtn, fullBtn, settingsBtn]
        topbarRightButtons.forEach(topbar.addSubview)
        layoutTopbar()
    }

    private func layoutTopbar() {
        guard bounds.width > 0 else { return }
        let scrimH: CGFloat = chromeMode == .standalone ? (topInset + 64) : (topInset + 96)
        topScrim.frame = NSRect(x: 0, y: 0, width: bounds.width, height: scrimH)
        scrimGradient.frame = topScrim.bounds
        topScrim.alphaValue = barHidden ? 0 : 1

        if chromeMode == .standalone {
            standaloneDragBar.isHidden = false
            standaloneDragBar.frame = NSRect(x: 0, y: 0, width: bounds.width, height: barHidden ? 12 : (topInset + 48))
            return
        }

        let topH: CGFloat = 34
        let topY = barHidden ? (topInset - topH - 10) : (topInset + 4)
        topbar.frame = NSRect(x: 0, y: topY, width: bounds.width, height: topH)
        topbar.alphaValue = barHidden ? 0 : 1

        let s = TopbarIconButton.size
        let itemGap: CGFloat = 3
        let groupGap: CGFloat = 8
        let rightCount = topbarRightButtons.count
        let rightW = CGFloat(rightCount) * s + CGFloat(max(0, rightCount - 1)) * itemGap
        var rx = bounds.width - 14 - rightW
        for b in topbarRightButtons {
            b.frame = NSRect(x: rx, y: (topH - s) / 2, width: s, height: s)
            rx += s + itemGap
        }

        var navW: CGFloat = 0
        for (idx, item) in topbarNavItems.enumerated() {
            if idx > 0 { navW += item.groupStart ? groupGap : itemGap }
            navW += s
        }
        let maxRight = bounds.width - 14 - rightW - 14
        var nx = max(14, min((bounds.width - navW) / 2, maxRight - navW))
        for (idx, item) in topbarNavItems.enumerated() {
            if idx > 0 { nx += item.groupStart ? groupGap : itemGap }
            item.button.frame = NSRect(x: nx, y: (topH - s) / 2, width: s, height: s)
            item.button.isHidden = (nx + s > maxRight)
            nx += s
        }
    }

    private func cats() -> [(String, String)] {
        switch source {
        case "pixiv":
            var list = Self.pixivCats.filter { $0.0 != "r18" || prefs.showSensitive }
            if let q = query["pixiv"], !q.isEmpty { list.append(("search", "「\(q)」")) }
            if let c = cat["pixiv"], c.hasPrefix("related:") { list.append((c, "相关作品")) }
            if let c = cat["pixiv"], c.hasPrefix("author:") {
                let label = authorMeta?.name.isEmpty == false ? "画师：\(authorMeta!.name)" : "画师主页"
                list.append((c, label))
            }
            return list
        case "pinterest":
            var list = [("home", "推荐")] + boards.map { ("board:" + $0.id, $0.name) }
            if let q = query["pinterest"], !q.isEmpty { list.append(("search", "「\(q)」")) }
            if let c = cat["pinterest"], c.hasPrefix("related:") { list.append((c, "相关")) }
            return list
        default:
            if cat["mine"] == "trash" {
                return [("trash", "已删除 \(trashed.count)"), ("all", "返回图库")]
            }
            if let q = query["mine"], !q.isEmpty, cat["mine"] == "search" {
                return [("search", "「\(q)」"), ("clear_search", "清除")] + Self.mineCats
            }
            return Self.mineCats
        }
    }

    private func subs() -> [(String, String)] {
        guard source == "pixiv" else { return [] }
        if cat["pixiv"] == "ranking" { return Self.rankSub }
        if cat["pixiv"] == "r18" { return Self.r18Sub }
        if cat["pixiv"]?.hasPrefix("author:") == true { return Self.authorSub }
        return []
    }

    private func currentWallThemeLabel() -> String {
        if wallTheme.isEmpty { return "主题" }
        return wallThemes.first(where: { $0.id == wallTheme })?.label ?? "主题"
    }

    private func showWallThemes() {
        let walls = resolvedWalls().filter { !trashed.contains("wall:" + $0.localKey) }
        var counts: [String: Int] = [:]
        for w in walls { counts[w.themeID, default: 0] += 1 }
        let anchorTitle = currentWallThemeLabel() + " ▾"
        let controller = GalleryPopoverContentController(
            title: "壁纸主题",
            width: 312,
            sections: { [weak self] in
                guard let self else { return [] }
                var opts: [GalleryPopoverContentController.ChipOption] = [
                    .init("全部壁纸 (\(walls.count))", active: self.wallTheme.isEmpty) { [weak self] in
                        self?.wallTheme = ""
                        self?.rebuildBar()
                        self?.reload()
                        self?.activePopover?.performClose(nil)
                    },
                ]
                for t in self.wallThemes {
                    let n = counts[t.id] ?? 0
                    opts.append(.init("\(t.label) (\(n))", active: self.wallTheme == t.id) { [weak self] in
                        self?.wallTheme = t.id
                        self?.rebuildBar()
                        self?.reload()
                        self?.activePopover?.performClose(nil)
                    })
                }
                return [.init(title: "按主题筛选", options: opts)]
            }
        )
        presentPopover(controller, under: anchorTitle)
    }

    private func triggerShuffle() {
        shuffleSeed = UInt32.random(in: 1...UInt32.max)
        rebuildBar()
        reload()
    }

    private var hasActiveSearchFilter: Bool {
        (searchOpts["target"] ?? "tag") != "tag"
            || (searchOpts["sort"] ?? "popular_desc") != "popular_desc"
            || !(searchOpts["since"] ?? "").isEmpty
            || !(searchOpts["min_bm"] ?? "").isEmpty
            || searchOpts["no_ai"] == "1"
    }

    private func rebuildBar() {
        bar.subviews.forEach { $0.removeFromSuperview() }
        barRows = []
        catGroupIndex = nil
        standaloneAuthBtn = nil
        standaloneAppearanceBtn = nil

        func group(_ buttons: [BarButton], row: Int = 0, side: Int = 0) -> Int {
            let c = GlassCapsule()
            buttons.forEach(c.addSubview)
            bar.addSubview(c)
            let idx = barRows.count
            barRows.append((c, buttons, row, side))
            return idx
        }
        if !feedStack.isEmpty {
            let backBtn = BarButton("返回", symbol: "chevron.left", showsTitleWithSymbol: true) { [weak self] in self?.popFeedSnapshot() }
            _ = group([backBtn], row: 0, side: 0)
        }
        _ = group(Self.sources.map { s in
            let b = BarButton(s.label) { [weak self] in self?.switchSource(s.id) }
            b.isOn = s.id == source
            return b
        }, row: 0, side: 0)
        let cur = cat[source] ?? ""
        catGroupIndex = group(cats().map { c in
            let b = BarButton(c.1) { [weak self] in self?.switchCat(c.0) }
            b.isOn = c.0 == cur
            return b
        }, row: 0, side: 0)
        if source == "mine", cur == "all" {
            let b = BarButton(shuffleSeed != 0 ? "换一批" : "随机逛逛", symbol: "shuffle") { [weak self] in self?.triggerShuffle() }
            b.isOn = shuffleSeed != 0
            b.toolTip = shuffleSeed != 0 ? "再换一批 (S)" : "随机逛逛 (S)"
            _ = group([b], row: 0, side: 0)
        } else if source == "mine", cur == "walls" {
            let b = BarButton(currentWallThemeLabel() + " ▾") { [weak self] in self?.showWallThemes() }
            b.isOn = !wallTheme.isEmpty
            _ = group([b], row: 0, side: 0)
        }

        var searchGroup: [BarButton] = []
        let searchBtn = BarButton("搜索", symbol: "magnifyingglass", showsTitleWithSymbol: chromeMode == .embeddedShell) { [weak self] in self?.openSearch() }
        searchBtn.toolTip = "搜索图库 (/ 或 ⌘F)"
        searchGroup.append(searchBtn)
        if source == "pixiv", cur == "search" {
            let filterBtn = BarButton("筛选") { [weak self] in self?.showSearchFilter() }
            filterBtn.isOn = hasActiveSearchFilter
            filterBtn.showDot = hasActiveSearchFilter
            searchGroup.append(filterBtn)
        }

        if chromeMode == .standalone {
            let mangaBtn = BarButton("本机漫画", symbol: "book.closed") { [weak self] in self?.onOpenManga?() }
            mangaBtn.toolTip = "本机漫画阅读器（⌘⇧M）"
            let reloadBtn = BarButton("刷新", symbol: "arrow.clockwise") { [weak self] in self?.reloadFeed() }
            reloadBtn.toolTip = "刷新当前列表（⌘R）"
            let appBtn = BarButton("切换外观", symbol: GalleryTheme.isLight ? "moon" : "sun.max") { [weak self] in
                guard let self else { return }
                if let toggle = self.onToggleAppearance { toggle() } else { self.setAppearance(light: !GalleryTheme.isLight) }
            }
            appBtn.toolTip = GalleryTheme.isLight ? "切换到画境深色（⌘⇧L）" : "切换到现代浅色（⌘⇧L）"
            standaloneAppearanceBtn = appBtn
            let settingsBtn = BarButton("显示设置", symbol: "slider.horizontal.3") { [weak self] in self?.showSettings() }
            settingsBtn.toolTip = "显示设置（⌘,）"
            let authStatus = GalleryAPI.shared.authProvider?.status ?? .unauthenticated
            let authBtn = BarButton("箱庭账号", symbol: authStatus.isAuthenticated ? "person.crop.circle.fill" : "person.crop.circle") { [weak self] in self?.onOpenAuth?() }
            authBtn.showDot = !authStatus.isAuthenticated
            let account = GalleryAPI.shared.authProvider?.accountDisplayName.map { "（\($0)）" } ?? ""
            authBtn.toolTip = authStatus.detailMessage + account
            standaloneAuthBtn = authBtn
            _ = group(searchGroup, row: 0, side: 1)
            _ = group([mangaBtn, reloadBtn, appBtn, settingsBtn, authBtn], row: 0, side: 1)
        } else {
            _ = group(searchGroup, row: 0, side: 0)
            _ = group([BarButton("去画桌", symbol: "pencil") { [weak self] in self?.onOpenAtelier?() },
                       BarButton("显示设置", symbol: "slider.horizontal.3") { [weak self] in self?.showSettings() }], row: 0, side: 0)
        }

        let sub = subs()
        if !sub.isEmpty {
            let key = cat["pixiv"] ?? ""
            if key.hasPrefix("author:") {
                _ = group(sub.map { s in
                    let b = BarButton(s.1) { [weak self] in self?.switchAuthorMode(s.0) }
                    b.isOn = s.0 == authorMode
                    return b
                }, row: 1, side: 2)
                if let meta = authorMeta {
                    let followTitle = authorFollowPending ? "…" : (meta.followed ? "已关注" : "关注画师")
                    let fb = BarButton(followTitle) { [weak self] in
                        guard let self, let m = self.authorMeta, !self.authorFollowPending else { return }
                        self.authorFollowPending = true
                        self.rebuildBar()
                        self.toggleFollowAuthor(authorID: m.id, name: m.name, currentlyFollowed: m.followed) { _ in
                            self.authorFollowPending = false
                            self.rebuildBar()
                        }
                    }
                    fb.isOn = meta.followed
                    _ = group([fb], row: 1, side: 2)
                }
            } else {
                _ = group(sub.map { s in
                    let b = BarButton(s.1) { [weak self] in self?.switchSub(s.0) }
                    b.isOn = s.0 == subMode[key]
                    return b
                }, row: 1, side: 2)
            }
        }
        if masonry.topPad != contentTop {
            masonry.topPad = contentTop
            masonry.invalidateLayout()
        }
        layoutBar()
    }

    private func layoutBar() {
        guard bounds.width > 0 else { return }
        let h: CGFloat = 36, subH: CGFloat = 32, pad: CGFloat = 4, gapX: CGFloat = 6
        let rows = Dictionary(grouping: barRows.indices, by: { barRows[$0].row })
        let barH: CGFloat = rows.keys.contains(1) ? (h + 6 + subH) : h
        let shownY: CGFloat = (chromeMode == .standalone) ? (topInset + 8) : (topInset + 44)
        let hiddenY: CGFloat = -barH - 12
        bar.frame = NSRect(x: 0, y: barHidden ? hiddenY : shownY, width: bounds.width, height: barH)
        bar.alphaValue = barHidden ? 0 : 1

        func widthOf(_ i: Int) -> CGFloat {
            let visible = barRows[i].buttons.filter { !$0.isHidden }
            return visible.reduce(pad * 2) { $0 + $1.fittingWidth } + CGFloat(max(0, visible.count - 1)) * 2
        }

        for (row, idxs) in rows {
            let rowH = row == 0 ? h : subH
            let rowY: CGFloat = row == 0 ? 0 : (h + 6)
            let btnH: CGFloat = row == 0 ? BarButton.height : 24
            let btnPadY: CGFloat = (rowH - btnH) / 2

            if chromeMode == .standalone && row == 0 {
                let leftIdxs = idxs.filter { barRows[$0].side == 0 }
                let rightIdxs = idxs.filter { barRows[$0].side == 1 }
                let rightWidths = rightIdxs.map(widthOf)
                let rightTotal = rightWidths.reduce(0, +) + CGFloat(max(0, rightIdxs.count - 1)) * gapX
                let leftStart = max(14, leadingSafeInset + 8)
                let rightEdge = bounds.width - 14
                let availLeft = max(120, rightEdge - rightTotal - 14 - leftStart - CGFloat(max(0, leftIdxs.count - 1)) * gapX)

                var leftWidths = leftIdxs.map { i in barRows[i].buttons.reduce(pad * 2) { $0 + $1.fittingWidth } + CGFloat(max(0, barRows[i].buttons.count - 1)) * 2 }
                if let catGroup = catGroupIndex, let catPos = leftIdxs.firstIndex(of: catGroup) {
                    if leftWidths.reduce(0, +) > availLeft {
                        let room = max(72, availLeft - (leftWidths.reduce(0, +) - leftWidths[catPos]))
                        fitCats(catGroup, room: room)
                        leftWidths[catPos] = widthOf(catGroup)
                    } else {
                        barRows[catGroup].buttons.forEach { $0.isHidden = false }
                        barRows[catGroup].buttons.filter { $0.title == "⋯" }.forEach { b in
                            b.removeFromSuperview()
                            barRows[catGroup].buttons.removeAll { $0 === b }
                        }
                        leftWidths[catPos] = widthOf(catGroup)
                    }
                }

                var lx = leftStart
                for (k, i) in leftIdxs.enumerated() {
                    let g = barRows[i]
                    g.capsule.frame = NSRect(x: lx, y: rowY, width: leftWidths[k], height: rowH)
                    var bx = pad
                    for b in g.buttons where !b.isHidden {
                        b.frame = NSRect(x: bx, y: btnPadY, width: b.fittingWidth, height: btnH)
                        bx += b.fittingWidth + 2
                    }
                    lx += leftWidths[k] + gapX
                }

                var rx = rightEdge - rightTotal
                for (k, i) in rightIdxs.enumerated() {
                    let g = barRows[i]
                    g.capsule.frame = NSRect(x: rx, y: rowY, width: rightWidths[k], height: rowH)
                    var bx = pad
                    for b in g.buttons where !b.isHidden {
                        b.frame = NSRect(x: bx, y: btnPadY, width: b.fittingWidth, height: btnH)
                        bx += b.fittingWidth + 2
                    }
                    rx += rightWidths[k] + gapX
                }
                continue
            }

            var widths = idxs.map { i in barRows[i].buttons.reduce(pad * 2) { $0 + $1.fittingWidth } + CGFloat(max(0, barRows[i].buttons.count - 1)) * 2 }
            let avail = bounds.width - 32 - gapX * CGFloat(max(0, idxs.count - 1))
            if row == 0, let catGroup = catGroupIndex, let catPos = idxs.firstIndex(of: catGroup) {
                if widths.reduce(0, +) > avail {
                    let room = max(72, avail - (widths.reduce(0, +) - widths[catPos]))
                    fitCats(catGroup, room: room)
                    widths[catPos] = widthOf(catGroup)
                } else {
                    barRows[catGroup].buttons.forEach { $0.isHidden = false }
                    barRows[catGroup].buttons.filter { $0.title == "⋯" }.forEach { b in
                        b.removeFromSuperview()
                        barRows[catGroup].buttons.removeAll { $0 === b }
                    }
                    widths[catPos] = widthOf(catGroup)
                }
            }
            var x = max(16, (bounds.width - widths.reduce(0, +) - gapX * CGFloat(max(0, idxs.count - 1))) / 2)
            for (k, i) in idxs.enumerated() {
                let g = barRows[i]
                g.capsule.frame = NSRect(x: x, y: rowY, width: widths[k], height: rowH)
                var bx = pad
                for b in g.buttons where !b.isHidden {
                    b.frame = NSRect(x: bx, y: btnPadY, width: b.fittingWidth, height: btnH)
                    bx += b.fittingWidth + 2
                }
                x += widths[k] + gapX
            }
        }
    }

    private func fitCats(_ gi: Int, room: CGFloat) {
        var buttons = barRows[gi].buttons.filter { $0.title != "⋯" }
        barRows[gi].buttons.filter { $0.title == "⋯" }.forEach { $0.removeFromSuperview() }
        let more = BarButton("⋯") { [weak self] in self?.showMoreCats() }
        var used: CGFloat = 8 + more.fittingWidth
        var hidden = false
        for b in buttons {
            let w = b.fittingWidth + 2
            if !hidden, used + w <= room || b.isOn { b.isHidden = false; used += w }
            else if b.isOn { b.isHidden = false; used += w }
            else { b.isHidden = true; hidden = true }
        }
        if hidden {
            barRows[gi].capsule.addSubview(more)
            buttons.append(more)
        }
        barRows[gi].buttons = buttons
    }

    private func showMoreCats() {
        let menu = NSMenu()
        let cur = cat[source] ?? ""
        for c in cats() {
            let it = NSMenuItem(title: c.1, action: #selector(pickCatFromMenu(_:)), keyEquivalent: "")
            it.target = self
            it.representedObject = c.0
            it.state = c.0 == cur ? .on : .off
            menu.addItem(it)
        }
        if let g = barRows.first(where: { $0.buttons.contains { $0.title == "⋯" } }), let b = g.buttons.last {
            menu.popUp(positioning: nil, at: NSPoint(x: 0, y: b.bounds.maxY + 8), in: b)
        }
    }
    @objc private func pickCatFromMenu(_ sender: NSMenuItem) {
        if let id = sender.representedObject as? String { switchCat(id) }
    }

    private func setBarHidden(_ hidden: Bool) {
        guard hidden != barHidden else { return }
        barHidden = hidden
        if hidden { activePopover?.performClose(nil) }
        let dur = NSWorkspace.shared.accessibilityDisplayShouldReduceMotion ? 0 : GalleryMotion.move
        let shownY: CGFloat = (chromeMode == .standalone) ? (topInset + 8) : (topInset + 44)
        let hiddenY: CGFloat = -bar.frame.height - 12
        NSAnimationContext.runAnimationGroup { ctx in
            ctx.duration = dur
            ctx.timingFunction = GalleryMotion.ease
            ctx.allowsImplicitAnimation = true
            if chromeMode == .embeddedShell {
                topbar.animator().alphaValue = hidden ? 0 : 1
                var tf = topbar.frame
                tf.origin.y = hidden ? (topInset - tf.height - 10) : (topInset + 4)
                topbar.animator().frame = tf
            } else {
                standaloneDragBar.frame = NSRect(x: 0, y: 0, width: bounds.width, height: hidden ? 12 : (topInset + 48))
            }
            topScrim.animator().alphaValue = hidden ? 0 : 1
            var f = bar.frame
            f.origin.y = hidden ? hiddenY : shownY
            bar.animator().frame = f
            bar.animator().alphaValue = hidden ? 0 : 1
        }
    }

    // MARK: 切换

    private func switchSource(_ id: String) {
        guard id != source else { return }
        feedStack.removeAll()
        source = id
        UserDefaults.standard.set(id, forKey: "galleryNativeSource")
        rebuildBar()
        reload()
    }

    private func switchCat(_ id: String) {
        if source == "mine", id == "clear_search" {
            query["mine"] = ""
            cat["mine"] = "all"
            rebuildBar()
            reload()
            return
        }
        if source == "mine", id == "all", cat["mine"] == "all", shuffleSeed != 0 {
            shuffleSeed = 0
            rebuildBar()
            reload()
            return
        }
        if source == "mine", id != "search" { query["mine"] = "" }
        guard id != cat[source] else { bring(0, toTop: true); return }
        cat[source] = id
        rebuildBar()
        reload()
    }

    private func switchSub(_ id: String) {
        guard let key = cat["pixiv"], subMode[key] != id else { return }
        subMode[key] = id
        rebuildBar()
        reload()
    }

    private func switchAuthorMode(_ id: String) {
        guard authorMode != id else { return }
        authorMode = id
        rebuildBar()
        reload()
    }

    private func pushFeedSnapshot() {
        let snap = FeedSnapshot(
            source: source,
            cat: cat[source] ?? "",
            subMode: subMode,
            query: query[source] ?? "",
            searchOpts: searchOpts,
            authorMeta: authorMeta,
            authorMode: authorMode,
            items: items,
            seen: seen,
            next: next,
            exhausted: exhausted,
            emptyPages: emptyPages,
            scrollY: scroll.documentVisibleRect.minY,
            selected: selected
        )
        feedStack.append(snap)
        if feedStack.count > 12 { feedStack.removeFirst() }
    }

    func popFeedSnapshot() {
        guard let snap = feedStack.popLast() else { return }
        gen += 1
        loading = false
        source = snap.source
        UserDefaults.standard.set(source, forKey: "galleryNativeSource")
        cat[source] = snap.cat
        subMode = snap.subMode
        query[source] = snap.query
        searchOpts = snap.searchOpts
        authorMeta = snap.authorMeta
        authorMode = snap.authorMode
        items = snap.items
        seen = snap.seen
        next = snap.next
        exhausted = snap.exhausted
        emptyPages = snap.emptyPages
        selected = snap.selected
        masonry.aspects = items.map(\.aspect)
        rebuildBar()
        applyGridSnapshot()
        grid.layoutSubtreeIfNeeded()
        setStatus(items.isEmpty ? "这里还没有图" : nil, busy: false)
        setBarHidden(false)
        let targetY = min(max(0, snap.scrollY), max(0, grid.frame.height - scroll.contentView.bounds.height))
        scroll.contentView.scroll(to: NSPoint(x: 0, y: targetY))
        scroll.reflectScrolledClipView(scroll.contentView)
        lastScrollY = targetY
        reportState()
    }

    private func stepCat(_ d: Int) {
        let list = cats()
        guard let i = list.firstIndex(where: { $0.0 == cat[source] }), list.count > 1 else { return }
        switchCat(list[(i + d + list.count) % list.count].0)
    }

    // MARK: 取数据

    private static let safe = CharacterSet(charactersIn: "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~")
    private func qs(_ pairs: [(String, String)]) -> String {
        pairs.map { $0.0 + "=" + ($0.1.addingPercentEncoding(withAllowedCharacters: Self.safe) ?? "") }.joined(separator: "&")
    }

    private func feedPath(next: String) -> String {
        let c = cat[source] ?? ""
        var p: [(String, String)] = [("source", source)]
        if c.hasPrefix("board:") { p += [("feed", "board"), ("board", String(c.dropFirst(6)))] }
        else if c.hasPrefix("related:") { p += [("feed", "related"), ("id", String(c.dropFirst(8)))] }
        else if c.hasPrefix("author:") { p += [("feed", "author"), ("author_id", String(c.dropFirst(7))), ("mode", authorMode)] }
        else { p.append(("feed", c)) }
        if source == "pixiv", c == "ranking" || c == "r18" { p.append(("mode", subMode[c] ?? "")) }
        if c == "search" {
            p.append(("q", query[source] ?? ""))
            if source == "pixiv" { for (k, v) in searchOpts where !v.isEmpty { p.append((k, v)) } }
        }
        if !next.isEmpty { p.append(("next", next)) }
        return "/api/gallery/feed?" + qs(p)
    }

    private func cancelAllPrefetches() {
        prefetchTasks.values.forEach { $0.cancel() }
        prefetchTasks.removeAll()
    }

    private func reload() {
        gen += 1
        cancelAllPrefetches()
        exitMultiSelect(refreshTiles: false)
        items = []; seen = []; next = ""; mineSongArtNext = nil; exhausted = false; loading = false; emptyPages = 0; selected = nil
        masonry.aspects = []
        applyGridSnapshot()
        scroll.contentView.scroll(to: .zero)
        scroll.reflectScrolledClipView(scroll.contentView)
        setBarHidden(false)
        loadMore()
        reportState()
    }

    private func resolvedWalls() -> [GalleryItem] {
        rawWalls.compactMap { GalleryItem(wall: $0, galleryURLs: galleryURLs, directURLs: galleryDirectURLs) }
    }

    private func fetchWallCatalog() async -> ([(id: String, label: String)], [[String: Any]]) {
        guard let loader = onLoadWallCatalog else { return ([], []) }
        return await withCheckedContinuation { cont in
            loader { themes, walls in cont.resume(returning: (themes, walls)) }
        }
    }

    private func ensureMineBase() async throws {
        let directStale = mineDirectFetchedAt.map { Date().timeIntervalSince($0) >= Self.mineDirectRefreshInterval } ?? true
        if !mineCatalogLoaded || directStale {
            if !mineCatalogLoaded {
                let (themes, walls) = await fetchWallCatalog()
                if !themes.isEmpty { wallThemes = themes }
                if !walls.isEmpty {
                    rawWalls = walls
                    mineCatalogLoaded = true
                }
            }
            do {
                let out = try await GalleryAPI.shared.json("/api/gallery/media?kind=wall&limit=500&direct=1")
                if let list = out["items"] as? [[String: Any]] {
                    var urls: [String: String] = [:]
                    var directs: [String: String] = [:]
                    for it in list {
                        if let k = it["local_key"] as? String, !k.isEmpty,
                           let pid = it["photos_media_id"] as? String, !pid.isEmpty,
                           let u = it["url"] as? String, !u.isEmpty {
                            urls[k] = u
                            if let db = it["direct_base_url"] as? String, !db.isEmpty {
                                directs[k] = db
                            }
                        }
                    }
                    galleryURLs = urls
                    galleryDirectURLs = directs
                    mineDirectFetchedAt = Date()
                    // 若网页目录未就绪，先拿相册壁纸兜底显示，下次再补拉完整目录
                    if rawWalls.isEmpty {
                        rawWalls = list.compactMap { it in
                            guard let k = it["local_key"] as? String, !k.isEmpty,
                                  let u = (it["local_src"] as? String).flatMap({ $0.isEmpty ? nil : $0 }) ?? (it["url"] as? String) else { return nil }
                            return ["id": k, "src": u, "name": it["title"] as? String ?? k, "theme_id": "scenery", "theme_label": "壁纸"]
                        }
                    }
                }
            } catch let gErr as GalleryError where gErr.status == 401 {
                if rawWalls.isEmpty { throw gErr }
            } catch {
                // 非 401 错继续用本地壁纸目录兜底
            }
        }
        if let t = try? await GalleryAPI.shared.json("/api/gallery/trash") {
            let bin = (t["items"] as? [[String: Any]] ?? []).compactMap { d -> String? in
                guard let k = d["kind"] as? String, let key = d["key"] as? String else { return nil }
                return k + ":" + key
            }
            let had = trashed.isEmpty
            trashed = Set(bin)
            if had != trashed.isEmpty { rebuildBar() }
        }
    }

    private func ensureMineWorks(force: Bool = false) async throws {
        if mineWorksLoaded && !force { return }
        do {
            let out = try await GalleryAPI.shared.json("/api/atelier/results?scope=works&limit=300&direct=1")
            if let list = out["images"] as? [[String: Any]] {
                mineWorks = list.compactMap(GalleryItem.init(atelier:))
            }
            mineWorksLoaded = true
        } catch let gErr as GalleryError where gErr.status == 401 {
            throw gErr
        } catch {}
        if let out = try? await GalleryAPI.shared.json("/api/nijika/drawings?limit=100"),
           let list = out["drawings"] as? [[String: Any]] {
            mineDrawings = list.compactMap(GalleryItem.init(drawing:))
            mineWorksLoaded = true
        }
    }

    private func ensureMineFeatured(force: Bool = false) async throws {
        if mineFeaturedLoaded && !force { return }
        do {
            let out = try await GalleryAPI.shared.json("/api/atelier/results?scope=song_art&featured=1&limit=120&direct=1")
            if let list = out["images"] as? [[String: Any]] {
                mineFeaturedSongArt = list.compactMap(GalleryItem.init(atelier:))
                if let total = (out["total"] as? NSNumber)?.intValue { mineSongArtTotal = total }
            }
            mineFeaturedLoaded = true
        } catch let gErr as GalleryError where gErr.status == 401 {
            throw gErr
        } catch {}
    }

    private func loadMine(gen g: Int) {
        let cur = cat["mine"] ?? "all"
        let isSongArtPage = (cur == "song_art")
        let cursor = mineSongArtNext
        Task { @MainActor [weak self] in
            guard let self else { return }
            do {
                if isSongArtPage {
                    var path = "/api/atelier/results?scope=song_art&limit=120&direct=1"
                    if let cursor { path += "&before_id=\(cursor)" }
                    let out = try await GalleryAPI.shared.json(path)
                    guard g == self.gen else { return }
                    let list = (out["images"] as? [[String: Any]] ?? []).compactMap(GalleryItem.init(atelier:))
                    let fresh = list.filter { self.seen.insert($0.key).inserted }
                    if let total = (out["total"] as? NSNumber)?.intValue { self.mineSongArtTotal = total }
                    let hasMore = (out["has_more"] as? Bool) ?? false
                    self.mineSongArtNext = hasMore ? (out["next_before_id"] as? NSNumber)?.intValue : nil
                    self.exhausted = (self.mineSongArtNext == nil)
                    self.loading = false
                    self.append(fresh)
                    self.setStatus(self.items.isEmpty ? "还没有曲绘" : nil, busy: false)
                    if !self.exhausted { self.loadMoreIfNeeded() }
                    return
                }

                try await self.ensureMineBase()
                guard g == self.gen else { return }
                let allWalls = self.resolvedWalls()
                let aliveWalls = allWalls.filter { !self.trashed.contains("wall:" + $0.localKey) }
                var result: [GalleryItem] = []

                if cur == "trash" {
                    try await self.ensureMineWorks()
                    guard g == self.gen else { return }
                    result = (self.mineDrawings + allWalls).filter { self.trashed.contains($0.mineKind + ":" + $0.localKey) }
                } else if cur == "search", let q = self.query["mine"], !q.isEmpty {
                    try await self.ensureMineWorks()
                    var songHits: [GalleryItem] = []
                    if let out = try? await GalleryAPI.shared.json("/api/atelier/results?" + self.qs([("scope", "song_art"), ("q", q), ("limit", "120"), ("direct", "1")])),
                       let list = out["images"] as? [[String: Any]] {
                        songHits = list.compactMap(GalleryItem.init(atelier:))
                    }
                    guard g == self.gen else { return }
                    let workHits = GalleryMineOrganizer.mergeWorks(works: self.mineWorks, drawings: self.mineDrawings, trashed: self.trashed)
                        .filter { GalleryMineOrganizer.match($0, query: q) }
                    let wallHits = aliveWalls.filter { GalleryMineOrganizer.match($0, query: q) }
                    let seenAids = Set(workHits.compactMap(\.atelierImageID))
                    result = workHits + wallHits + songHits.filter { it in !(it.atelierImageID.map { seenAids.contains($0) } ?? false) }
                } else if cur == "walls" {
                    let filtered = self.wallTheme.isEmpty ? aliveWalls : aliveWalls.filter { $0.themeID == self.wallTheme }
                    result = self.wallTheme.isEmpty ? GalleryMineOrganizer.spreadWallsByTheme(filtered, themes: self.wallThemes) : filtered
                } else if cur == "works" {
                    try await self.ensureMineWorks(force: true)
                    guard g == self.gen else { return }
                    result = GalleryMineOrganizer.mergeWorks(works: self.mineWorks, drawings: self.mineDrawings, trashed: self.trashed)
                } else {
                    try await self.ensureMineWorks()
                    try await self.ensureMineFeatured()
                    guard g == self.gen else { return }
                    let mergedWorks = GalleryMineOrganizer.mergeWorks(works: self.mineWorks, drawings: self.mineDrawings, trashed: self.trashed)
                    result = GalleryMineOrganizer.buildAllFeed(walls: aliveWalls, works: mergedWorks, songArts: self.mineFeaturedSongArt, themes: self.wallThemes, seed: self.shuffleSeed)
                }

                let fresh = result.filter { self.seen.insert($0.key).inserted }
                self.exhausted = true
                self.loading = false
                self.append(fresh)
                if self.items.isEmpty {
                    let emptyMsg = cur == "trash" ? "没有删掉的图" : (cur == "search" ? "没搜到相关的壁纸、画作或曲绘" : "这里还没有图")
                    self.setStatus(emptyMsg, busy: false)
                } else {
                    self.setStatus(nil, busy: false)
                }
            } catch {
                guard g == self.gen else { return }
                self.loading = false
                self.exhausted = true
                let gErr = error as? GalleryError
                let msg = gErr?.message ?? "没取到图"
                if self.items.isEmpty {
                    let needsAuth = (self.chromeMode == .standalone && gErr?.status == 401)
                    self.setStatus(msg, busy: false, canRetry: true, actionTitle: needsAuth ? "登录箱庭" : "重试")
                } else {
                    self.toast(msg)
                }
            }
        }
    }

    // MARK: 和网页那边交接（虹夏同看、设成壁纸）

    /// 攒到这一轮事件末尾再报一次，连着变几样只报一回
    func reportState() {
        guard !isClosed, !reportQueued else { return }
        reportQueued = true
        DispatchQueue.main.async { [weak self] in
            guard let self, !self.isClosed else { return }
            self.reportQueued = false
            let it = self.viewer != nil ? (self.viewer?.currentDisplayedItem ?? self.viewingIndex.flatMap(self.viewerItem)) : nil
            let state: [String: Any] = [
                "viewing": self.viewer != nil,
                "index": self.viewer != nil ? (self.viewingIndex ?? 0) : (self.selected ?? 0),
                "item_id": it.map { $0.isRemote ? $0.id : ($0.localKey.isEmpty ? $0.id : $0.localKey) } ?? "",
                "name": it?.title ?? "",
                "source": self.source,
                "columns": self.masonry.columns,
                "faved": it?.faved ?? false,
            ]
            self.onState?(state, "看图")
        }
    }

    /// 虹夏下的指令（和网页版看图认的是同一套：下一张、上一张、关掉、收藏、相关、列数、换来源、打开某张）
    func perform(_ action: String, _ args: [String: Any]) -> (ok: Bool, reason: String) {
        switch action {
        case "next", "previous":
            if let v = viewer { v.remoteStep(action == "next" ? 1 : -1) }
            else {
                guard !items.isEmpty else { return (false, "没有可看的图") }
                openViewer(at: selected ?? firstVisibleIndex() ?? 0, quick: false)
            }
        case "close":
            viewer?.close()
        case "fav":
            guard viewer != nil, let i = viewingIndex else { return (false, "没在鉴赏，没法收藏") }
            favorite(i)
        case "related":
            guard viewer != nil, let i = viewingIndex else { return (false, "没在鉴赏") }
            showRelated(of: i)
        case "columns":
            guard let n = ((args["columns"] ?? args["n"]) as? NSNumber)?.intValue else { return (false, "列数无效") }
            setColumns(n)
        case "source":
            let next = (args["source"] as? String ?? "").trimmingCharacters(in: .whitespaces)
            guard ["mine", "pixiv", "pinterest"].contains(next) else { return (false, "来源只能是 mine / pixiv / pinterest") }
            switchSource(next)
        case "open":
            let want = (args["item_id"] as? String ?? args["id"] as? String ?? "").trimmingCharacters(in: .whitespaces)
            var idx = (args["index"] as? NSNumber)?.intValue ?? -1
            if !want.isEmpty { idx = items.firstIndex { $0.id == want || $0.localKey == want } ?? -1 }
            guard idx >= 0, idx < items.count else { return (false, "当前网格里没有这张") }
            if viewer != nil { viewer?.closeSync() }
            openViewer(at: idx, quick: false)
        default:
            return (false, "看图不支持 \(action)")
        }
        return (true, "")
    }

    private func loadMore() {
        guard !loading, !exhausted else { return }
        if chromeMode == .standalone, let provider = GalleryAPI.shared.authProvider, !provider.status.isAuthenticated {
            exhausted = true
            setStatus(provider.status.detailMessage, busy: false, canRetry: true, actionTitle: "登录箱庭")
            return
        }
        loading = true
        let g = gen
        if items.isEmpty { setStatus(nil, busy: true) }
        if source == "mine" {
            loadMine(gen: g)
            return
        }
        let inR18 = cat["pixiv"] == "r18" && source == "pixiv"
        let path = feedPath(next: next)
        Task { @MainActor [weak self] in
            do {
                let out = try await GalleryAPI.shared.json(path)
                guard let self, g == self.gen else { return }
                let raw = out["items"] as? [[String: Any]] ?? []
                let page = raw.compactMap(GalleryItem.init(remote:))
                let fresh = page.filter { !self.prefs.hides($0, inR18: inR18) && self.seen.insert($0.key).inserted }
                self.next = out["next"] as? String ?? ""
                self.exhausted = self.next.isEmpty
                self.loading = false
                self.append(fresh)
                self.emptyPages = fresh.isEmpty ? self.emptyPages + 1 : 0
                if self.items.isEmpty, self.exhausted || self.emptyPages >= 4 {
                    self.exhausted = true
                    self.setStatus("没有找到图", busy: false)
                } else {
                    if !self.items.isEmpty { self.setStatus(nil, busy: false) }
                    if self.emptyPages < 4 { self.loadMoreIfNeeded() } else { self.exhausted = true }
                }
            } catch {
                guard let self, g == self.gen else { return }
                self.loading = false
                self.exhausted = true
                let gErr = error as? GalleryError
                let msg = gErr?.message ?? "没取到图"
                if self.items.isEmpty {
                    let needsAuth = (self.chromeMode == .standalone && gErr?.status == 401)
                    self.setStatus(msg, busy: false, canRetry: true, actionTitle: needsAuth ? "登录箱庭" : "重试")
                } else {
                    self.toast(msg)
                }
            }
        }
    }

    private func append(_ fresh: [GalleryItem]) {
        guard !fresh.isEmpty else { return }
        let start = items.count
        items += fresh
        masonry.aspects += fresh.map(\.aspect)
        _ = start
        applyGridSnapshot()
        viewer?.dataDidGrow()
    }

    private func applyGridSnapshot() {
        var snap = NSDiffableDataSourceSnapshot<Int, String>()
        snap.appendSections([0])
        snap.appendItems(items.map(\.key))
        gridSource.apply(snap, animatingDifferences: false)
    }

    private func loadMoreIfNeeded() {
        let vis = scroll.documentVisibleRect
        if grid.frame.height - vis.maxY < vis.height * 1.6 { loadMore() }
    }

    private let retryBtn: CapsuleActionButton = {
        let b = CapsuleActionButton("重试", style: .primary, height: 34, fontSize: 13.5)
        b.isHidden = true
        return b
    }()

    func reloadFeed() {
        if viewer != nil { viewer?.closeSync() }
        mineDirectFetchedAt = nil
        mineWorksLoaded = false
        mineFeaturedLoaded = false
        reload()
    }

    private var retryOpensAuth = false

    private func setStatus(_ text: String?, busy: Bool, canRetry: Bool = false, actionTitle: String = "重试") {
        status.stringValue = text ?? ""
        status.isHidden = text == nil
        retryOpensAuth = (actionTitle != "重试" && onOpenAuth != nil)
        retryBtn.title = actionTitle
        retryBtn.isHidden = !canRetry
        needsLayout = true
        if busy { spinner.startAnimation(nil) } else { spinner.stopAnimation(nil) }
    }

    @objc private func retryTapped() {
        if retryOpensAuth {
            onOpenAuth?()
            return
        }
        exhausted = false
        retryBtn.isHidden = true
        reload()
    }

    @objc private func didScroll() {
        let y = scroll.documentVisibleRect.minY
        // 往下滚工具条收起，往上滚或回到顶上就回来
        if y < 40 { setBarHidden(false) }
        else if y > lastScrollY + 6 { setBarHidden(true) }
        else if y < lastScrollY - 14 { setBarHidden(false) }
        lastScrollY = y
        loadMoreIfNeeded()
    }

    // MARK: 网格数据源

    func collectionView(_ collectionView: NSCollectionView, prefetchItemsAt indexPaths: [IndexPath]) {
        let scale = window?.backingScaleFactor ?? 2
        let cellPx = max(180, masonry.columnWidth) * scale
        for ip in indexPaths.prefix(24) where ip.item < items.count {
            guard prefetchTasks[ip] == nil else { continue }
            let it = items[ip.item]
            let path = (cellPx > 660 && it.source == "pixiv" && !it.regular.isEmpty) ? it.regular : it.thumb
            let fallback = (path == it.thumb) ? it.thumbFallback : it.regularFallback
            let cid = (path == it.thumb) ? it.cacheID("t") : ""
            let real = (it.w > 0 && it.h > 0) ? min(4, it.h / it.w) : it.aspect
            let cropGain = max(1, it.aspect / max(0.35, real))
            let want = GalleryImages.bucket(cellPx * max(1, real) * cropGain)
            if let task = GalleryImages.shared.prefetchThumb(path, fallback: fallback, cacheID: cid, maxPixel: want) {
                prefetchTasks[ip] = Task { @MainActor [weak self] in
                    await task.value
                    self?.prefetchTasks.removeValue(forKey: ip)
                }
            }
        }
    }

    func collectionView(_ collectionView: NSCollectionView, cancelPrefetchingForItemsAt indexPaths: [IndexPath]) {
        for ip in indexPaths {
            prefetchTasks.removeValue(forKey: ip)?.cancel()
        }
    }

    private func tile(at i: Int) -> TileView? { (grid.item(at: IndexPath(item: i, section: 0)) as? TileItem)?.tile }

    private func select(_ i: Int?) {
        if let old = selected { tile(at: old)?.selectedRing = false }
        selected = i
        if let i { tile(at: i)?.selectedRing = showRing; bring(i) }
    }

    /// 键盘回到看图上（切全屏、点过别处之后；搜索浮窗优先）
    func takeFocus() {
        guard !isClosed, window != nil else { return }
        window?.makeFirstResponder(search ?? viewer ?? self)
    }

    /// 切离原生看图时立即失活，避免淡出动画或异步回调把焦点抢回去
    func deactivate() {
        isClosed = true
        cancelAllPrefetches()
        activePopover?.performClose(nil)
        activePopover = nil
        confirmBar?.removeFromSuperview()
        confirmBar = nil
        search?.removeFromSuperview()
        search = nil
        viewer?.removeFromSuperview()
        viewer = nil
        viewingIndex = nil
    }

    // MARK: 大图

    private func openViewer(at index: Int, quick: Bool) {
        guard !isClosed, viewer == nil, index < items.count else { return }
        closeSearch()
        select(nil)
        selected = index
        let v = GalleryViewer(frame: bounds, topInset: topInset, leadingSafeInset: leadingSafeInset, start: index, host: self)
        viewer = v
        addSubview(v)
        spaceQuick = quick
        window?.makeFirstResponder(v)
        v.present()
        viewingIndex = index
        reportState()
    }

    func viewerDidClose() {
        viewer?.removeFromSuperview()
        viewer = nil
        viewingIndex = nil
        guard !isClosed else { return }
        reportState()
        window?.makeFirstResponder(self)
        if showRing, let s = selected { tile(at: s)?.selectedRing = true }
    }

    // 大图那边要的
    var viewerItemCount: Int { items.count }
    func viewerItem(_ i: Int) -> GalleryItem? { i >= 0 && i < items.count ? items[i] : nil }
    var viewerPrefs: GalleryPrefs { prefs }
    /// 这张图的格子在整页里的位置（不在屏幕上就先滚过去）
    func viewerTileFrame(_ i: Int, reveal: Bool) -> NSRect? {
        guard i < masonry.frames.count else { return nil }
        if reveal { bring(i) }
        let f = grid.convert(masonry.frames[i], to: self)
        return f.intersects(bounds) ? f : nil
    }
    func viewerTileImage(_ i: Int) -> CGImage? { tile(at: i)?.displayedImage }
    func viewerSetTileHidden(_ i: Int?, hidden: Bool) {
        if let i { tile(at: i)?.alphaValue = hidden ? 0 : 1 }
    }
    func viewerDidMove(to i: Int) {
        selected = i
        viewingIndex = i
        reportState()
        if i > items.count - 8 { loadMore() }
    }

    func favorite(_ index: Int, done: ((Bool) -> Void)? = nil) {
        guard let it = viewerItem(index) else { done?(false); return }
        favorite(item: it, done: done)
    }

    func favorite(item it: GalleryItem, done: ((Bool) -> Void)? = nil) {
        guard it.isRemote, !it.faved else { done?(false); return }
        setFavorite(item: it, wantFav: true, done: done)
    }

    func toggleFavorite(item it: GalleryItem, done: ((Bool) -> Void)? = nil) {
        guard it.isRemote else { done?(false); return }
        if it.faved && it.source != "pixiv" {
            toast("拼趣暂不支持取消收藏")
            done?(false)
            return
        }
        setFavorite(item: it, wantFav: !it.faved, done: done)
    }

    private func setFavorite(item it: GalleryItem, wantFav: Bool, done: ((Bool) -> Void)? = nil) {
        let key = it.key
        Task { @MainActor [weak self] in
            do {
                _ = try await GalleryAPI.shared.json(
                    "/api/gallery/fav",
                    method: "POST",
                    body: [
                        "source": it.source,
                        "id": it.id,
                        "fav": wantFav,
                        "private": self?.prefs.privateFav ?? false,
                    ]
                )
                guard let self else { return }
                if let i = self.items.firstIndex(where: { $0.key == key }) {
                    self.items[i].faved = wantFav
                    self.tile(at: i)?.configure(self.items[i], prefs: self.prefs, widthPt: self.masonry.columnWidth, scale: self.window?.backingScaleFactor ?? 2)
                }
                self.viewer?.syncFav(itemKey: key, faved: wantFav)
                if wantFav {
                    self.toast(it.source == "pixiv" ? "已收藏到 pixiv" : "已存进拼趣画板")
                } else {
                    self.toast("已取消收藏")
                }
                self.reportState()
                done?(true)
            } catch {
                self?.toast((error as? GalleryError)?.message ?? (wantFav ? "没收藏成" : "取消收藏失败"))
                done?(false)
            }
        }
    }

    private func contextMenu(for index: Int, event: NSEvent) {
        guard viewerItem(index) != nil else { return }
        let menu = itemMenu(for: index, page: 0)
        if menu.items.isEmpty { return }
        NSMenu.popUpContextMenu(menu, with: event, for: grid)
    }

    /// 一件作品能做的事：网格里右键、大图里「更多」都是这一份（系统菜单）。开头两行是作品信息
    func itemMenu(for index: Int, page: Int) -> NSMenu {
        guard let it = viewerItem(index) else { return NSMenu() }
        return itemMenu(for: it, page: page, gridIndex: index)
    }

    func itemMenu(for it: GalleryItem, page: Int, gridIndex: Int? = nil) -> NSMenu {
        let menu = NSMenu()
        menu.autoenablesItems = false
        menu.addNote(it.title.isEmpty ? (it.source == "mine" ? "我的图" : "无题") : it.title)
        var facts: [String] = []
        if !it.isRemote { facts.append(it.mineSourceLabel) }
        if !it.author.isEmpty { facts.append(it.author) }
        if it.w > 0, it.h > 0 { facts.append("\(Int(it.w)) × \(Int(it.h))") }
        if it.pageCount > 1 { facts.append("\(it.pageCount) 张") }
        if it.ai { facts.append("AI 生成") }
        if !facts.isEmpty { menu.addNote(facts.joined(separator: " · ")) }
        if !it.loc.isEmpty { menu.addNote(it.loc) }
        menu.addItem(.separator())
        if it.isRemote {
            if !it.faved {
                menu.add("收藏") { [weak self] in self?.favorite(item: it) }
            } else if it.source == "pixiv" {
                menu.add("取消收藏") { [weak self] in self?.toggleFavorite(item: it) }
            }
            menu.add("相关作品") { [weak self] in self?.showRelated(of: it) }
            if it.source == "pixiv", !it.authorID.isEmpty {
                let authorLabel = it.author.isEmpty ? "画师" : "画师「\(it.author)」"
                menu.add("看\(authorLabel)作品") { [weak self] in
                    self?.openAuthor(id: it.authorID, name: it.author, avatar: it.authorAvatar, followed: it.authorFollowed)
                }
            }
        }
        menu.add("拷贝图片") { [weak self] in
            let preview = gridIndex.flatMap { self?.viewerTileImage($0) }
            self?.copyImage(item: it, page: page, preview: preview)
        }
        menu.add(it.pageCount > 1 ? "下载这一页" : "下载") { [weak self] in self?.download(item: it, page: page) }
        menu.add("另存为…") { [weak self] in self?.downloadAs(item: it, page: page) }
        if !it.link.isEmpty {
            menu.add("在浏览器里打开") { if let u = URL(string: it.link) { NSWorkspace.shared.open(u) } }
            menu.add("拷贝链接") { [weak self] in
                NSPasteboard.general.clearContents()
                NSPasteboard.general.setString(it.link, forType: .string)
                self?.toast("已拷贝链接")
            }
        }
        let tagList = it.effectiveTagItems
        if !tagList.isEmpty {
            menu.addSub("搜这个标签") { sub in
                for t in tagList { sub.add(t.displayText) { [weak self] in self?.searchTag(t.name, source: it.source, exact: true) } }
            }
        }
        if !it.isRemote, it.mineKind == "wall" {
            // 和网页版同一条规则：独立端优先原图并带 OCI/静态回退，旧壳走站内地址
            let src = chromeMode == .standalone
                ? (it.full.isEmpty ? it.localSrc : it.full)
                : (it.localSrc.hasPrefix("/static/") ? it.localSrc : it.full)
            let fb = it.fullFallback.isEmpty ? it.localSrc : it.fullFallback
            menu.add("设成壁纸") { [weak self] in self?.triggerWallpaper(primary: src, fallback: fb, allScreens: false) }
            if chromeMode == .standalone, NSScreen.screens.count > 1 {
                menu.add("设成所有显示器壁纸") { [weak self] in self?.triggerWallpaper(primary: src, fallback: fb, allScreens: true) }
            }
        } else if !it.isRemote, it.mineKind == "atelier", let aid = it.atelierImageID {
            let wallSrc = it.full.isEmpty ? it.localSrc : it.full
            let fb = it.fullFallback.isEmpty ? it.localSrc : it.fullFallback
            menu.add("设成壁纸") { [weak self] in
                guard let self else { return }
                if self.chromeMode == .standalone {
                    self.triggerWallpaper(primary: wallSrc, fallback: fb, allScreens: false)
                    return
                }
                Task { @MainActor [weak self] in
                    do {
                        let out = try await GalleryAPI.shared.json("/api/atelier/images/\(aid)/mount", method: "POST", body: [:])
                        if let u = out["url"] as? String, !u.isEmpty { self?.onWallpaper?(u) }
                        else { self?.toast("已用作背景") }
                    } catch {
                        self?.toast((error as? GalleryError)?.message ?? "没挂上壁纸")
                    }
                }
            }
            if chromeMode == .standalone, NSScreen.screens.count > 1 {
                menu.add("设成所有显示器壁纸") { [weak self] in self?.triggerWallpaper(primary: wallSrc, fallback: fb, allScreens: true) }
            }
        } else if !it.isRemote, it.mineKind == "draw", !it.localKey.isEmpty {
            let wallSrc = it.full.isEmpty ? it.localSrc : it.full
            let fb = it.fullFallback.isEmpty ? it.localSrc : it.fullFallback
            menu.add("设成壁纸") { [weak self] in
                guard let self else { return }
                if self.chromeMode == .standalone {
                    self.triggerWallpaper(primary: wallSrc, fallback: fb, allScreens: false)
                    return
                }
                Task { @MainActor [weak self] in
                    do {
                        let out = try await GalleryAPI.shared.json("/api/nijika/drawings/\(it.localKey)/mount", method: "POST", body: [:])
                        if let u = out["url"] as? String, !u.isEmpty { self?.onWallpaper?(u) }
                        else { self?.toast("已用作背景") }
                    } catch {
                        self?.toast((error as? GalleryError)?.message ?? "没挂上壁纸")
                    }
                }
            }
            if chromeMode == .standalone, NSScreen.screens.count > 1 {
                menu.add("设成所有显示器壁纸") { [weak self] in self?.triggerWallpaper(primary: wallSrc, fallback: fb, allScreens: true) }
            }
        } else if chromeMode == .standalone {
            let src = it.fullURL(page: page)
            let fb = page == 0 ? it.fullFallback : ""
            if !src.isEmpty {
                menu.add("设成壁纸") { [weak self] in self?.triggerWallpaper(primary: src, fallback: fb, allScreens: false) }
                if NSScreen.screens.count > 1 {
                    menu.add("设成所有显示器壁纸") { [weak self] in self?.triggerWallpaper(primary: src, fallback: fb, allScreens: true) }
                }
            }
        }
        if let index = gridIndex, !it.isRemote, it.mineKind == "wall", !it.localKey.isEmpty {
            menu.addItem(.separator())
            if trashed.contains(it.mineKind + ":" + it.localKey) {
                menu.add("恢复") { [weak self] in self?.setTrashed(index, on: false) }
            } else {
                menu.add("删除（「已删除」里可以恢复）") { [weak self] in self?.setTrashed(index, on: true) }
            }
        } else if let index = gridIndex, !it.isRemote, ["atelier", "draw"].contains(it.mineKind) {
            menu.addItem(.separator())
            if it.mineKind == "draw", !it.localKey.isEmpty, trashed.contains("draw:" + it.localKey) {
                menu.add("恢复") { [weak self] in self?.setTrashed(index, on: false) }
            } else {
                menu.add("永久删除（同时移出谷歌相册「箱庭」）") { [weak self] in self?.permanentDelete(index) }
            }
        }
        if it.isRemote {
            menu.addItem(.separator())
            menu.add("屏蔽这件作品") { [weak self] in self?.mute(["muted_works": Array((self?.prefs.mutedWorks ?? []).union([it.key]))], label: "这件作品") }
            if !it.authorID.isEmpty {
                menu.add("屏蔽作者「\(it.author)」") { [weak self] in
                    guard let self else { return }
                    let id = it.source + ":" + it.authorID
                    let list = self.prefs.mutedAuthorList.filter { $0.id != id }.map { ["id": $0.id, "name": $0.name] } + [["id": id, "name": it.author]]
                    self.mute(["muted_authors": list], label: "作者「\(it.author)」")
                }
            }
            if !tagList.isEmpty {
                menu.addSub("屏蔽标签") { sub in
                    for t in tagList {
                        sub.add(t.displayText) { [weak self] in self?.mute(["muted_tags": Array((self?.prefs.mutedTags ?? []).union([t.name]))], label: "标签「\(t.name)」") }
                    }
                }
            }
        }
        return menu
    }

    // MARK: 相关作品、画师、关注、下载、屏蔽、标签搜索

    func showRelated(of index: Int) {
        guard let it = viewerItem(index) else { return }
        showRelated(of: it)
    }

    func showRelated(of it: GalleryItem) {
        guard it.isRemote else { return }
        viewer?.closeSync()
        pushFeedSnapshot()
        if source != it.source { source = it.source; UserDefaults.standard.set(source, forKey: "galleryNativeSource") }
        cat[source] = "related:" + it.id
        rebuildBar()
        reload()
    }

    func searchTag(_ tag: String, source src: String, exact: Bool = true) {
        viewer?.closeSync()
        pushFeedSnapshot()
        if src != "mine", source != src { source = src; UserDefaults.standard.set(src, forKey: "galleryNativeSource") }
        if source == "pixiv" { searchOpts["target"] = exact ? "exact" : "tag" }
        runSearch(tag, pushHistory: false)
    }

    func openAuthor(id: String, name: String, avatar: String = "", followed: Bool = false) {
        guard !id.isEmpty else { return }
        viewer?.closeSync()
        let targetCat = "author:" + id
        if source != "pixiv" || cat["pixiv"] != targetCat {
            pushFeedSnapshot()
        }
        source = "pixiv"
        UserDefaults.standard.set(source, forKey: "galleryNativeSource")
        authorMode = "all"
        authorMeta = GalleryAuthorInfo(id: id, name: name, avatar: avatar, followed: followed)
        cat["pixiv"] = targetCat
        rebuildBar()
        reload()
        let reqID = id
        Task { @MainActor [weak self] in
            let path = "/api/gallery/author?" + GalleryAPI.qs([("id", reqID)])
            guard let out = try? await GalleryAPI.shared.json(path),
                  let raw = out["author"] as? [String: Any],
                  let info = GalleryAuthorInfo(dict: raw),
                  let self, self.cat["pixiv"] == "author:" + reqID else { return }
            self.authorMeta = info
            self.rebuildBar()
        }
    }

    func toggleFollowAuthor(authorID: String, name: String, currentlyFollowed: Bool, completion: ((Bool) -> Void)? = nil) {
        let wantFollow = !currentlyFollowed
        Task { @MainActor [weak self] in
            do {
                let out = try await GalleryAPI.shared.json("/api/gallery/follow", method: "POST",
                                                           body: ["source": "pixiv", "author_id": authorID, "follow": wantFollow])
                let nowFollowed = out["followed"] as? Bool ?? wantFollow
                guard let self else { completion?(nowFollowed); return }
                for i in self.items.indices where self.items[i].authorID == authorID {
                    self.items[i].authorFollowed = nowFollowed
                }
                if self.authorMeta?.id == authorID {
                    self.authorMeta?.followed = nowFollowed
                    self.rebuildBar()
                }
                self.viewer?.syncFollow(authorID: authorID, followed: nowFollowed)
                let who = name.isEmpty ? "画师" : "「\(name)」"
                self.toast(nowFollowed ? "已关注\(who)" : "已取消关注\(who)")
                completion?(nowFollowed)
            } catch {
                self?.toast((error as? GalleryError)?.message ?? "关注状态没改成功")
                completion?(currentlyFollowed)
            }
        }
    }

    func muteTagFromDetail(_ tag: String) {
        setPref(["muted_tags": Array(prefs.mutedTags.union([tag]))], reload: false) { [weak self] in
            self?.toast("已屏蔽标签「\(tag)」（设置里可以取消）")
        }
    }

    /// 存到「下载」文件夹（原图；动图存动态 WebP）
    func download(_ index: Int, page: Int) {
        guard let it = viewerItem(index) else { return }
        download(item: it, page: page)
    }

    func download(item it: GalleryItem, page: Int) {
        downloadInternal(item: it, page: page, chooseLocation: false)
    }

    func downloadAs(item it: GalleryItem, page: Int) {
        downloadInternal(item: it, page: page, chooseLocation: true)
    }

    private func fetchImageBytes(for url: URL, fallbackPath: String = "") async throws -> (Data, HTTPURLResponse?) {
        if url.isFileURL {
            let data = try Data(contentsOf: url)
            return (data, nil)
        }
        let candidates = GalleryImages.candidatePaths(primary: url.absoluteString, fallback: fallbackPath)
            .compactMap { GalleryAPI.shared.url($0) }
        for target in candidates {
            if target.isFileURL {
                if let data = try? Data(contentsOf: target), !data.isEmpty { return (data, nil) }
                continue
            }
            do {
                let (data, resp) = try await GalleryAPI.shared.session.data(for: GalleryAPI.shared.authorizedRequest(for: target))
                if let http = resp as? HTTPURLResponse, (200..<400).contains(http.statusCode), !data.isEmpty {
                    return (data, http)
                }
            } catch {}
        }
        throw GalleryError(message: "没下载成", status: 0)
    }

    /// 优先拷贝原图（或已有最高清版本）写入系统剪贴板，供大图与瀑布流右键/⌘C 共用
    func copyImage(item it: GalleryItem, page: Int, preview: CGImage? = nil) {
        let path = it.fullURL(page: page)
        let fb = page == 0 ? it.fullFallback : ""
        let cid = page == 0 ? it.cacheID("f") : ""
        let logical = cid.isEmpty ? path : cid
        if let cachedFull = GalleryImages.shared.cached(logical, maxPixel: 0) {
            writeCGImageToPasteboard(cachedFull)
            toast("已拷贝原图")
            return
        }
        guard let url = GalleryAPI.shared.url(path) else {
            if let preview {
                writeCGImageToPasteboard(preview)
                toast("已拷贝图片")
            }
            return
        }
        if !url.isFileURL { toast("正在拷贝原图…") }
        Task { @MainActor [weak self] in
            guard let self else { return }
            if let (data, _) = try? await self.fetchImageBytes(for: url, fallbackPath: fb),
               let img = NSImage(data: data) ?? GalleryImages.decodeLocalImage(at: url, maxPixel: 0).map({ NSImage(cgImage: $0, size: NSSize(width: $0.width, height: $0.height)) }) {
                NSPasteboard.general.clearContents()
                NSPasteboard.general.writeObjects([img])
                self.toast("已拷贝原图")
                return
            }
            if let preview {
                self.writeCGImageToPasteboard(preview)
                self.toast("已拷贝当前清晰图")
            } else {
                self.toast("拷贝图片失败")
            }
        }
    }

    private func writeCGImageToPasteboard(_ cg: CGImage) {
        NSPasteboard.general.clearContents()
        NSPasteboard.general.writeObjects([NSImage(cgImage: cg, size: NSSize(width: cg.width, height: cg.height))])
    }

    private func downloadInternal(item it: GalleryItem, page: Int, chooseLocation: Bool) {
        let path = (page == 0 && !it.ugoira.isEmpty) ? it.ugoira : it.fullURL(page: page)
        let fb = (page == 0 && it.ugoira.isEmpty) ? it.fullFallback : ""
        guard let url = GalleryAPI.shared.url(path) else { return }
        toast("正在下载…")
        Task { @MainActor [weak self] in
            do {
                guard let self else { return }
                let (data, http) = try await self.fetchImageBytes(for: url, fallbackPath: fb)
                let mime = http?.value(forHTTPHeaderField: "Content-Type") ?? "image/jpeg"
                var ext = url.isFileURL
                    ? (url.pathExtension.isEmpty ? "jpg" : url.pathExtension.lowercased())
                    : (mime.split(separator: ";")[0].split(separator: "/").last.map(String.init) ?? "jpg")
                if ext == "jpeg" { ext = "jpg" }
                let safeTitle = it.title.trimmingCharacters(in: .whitespacesAndNewlines)
                    .replacingOccurrences(of: "/", with: "_")
                    .replacingOccurrences(of: ":", with: "_")
                let base = it.source == "local" && !safeTitle.isEmpty
                    ? safeTitle
                    : (it.isRemote ? "\(it.source)_\(it.id)" + (it.pageCount > 1 ? "_p\(page)" : "") : "箱庭_\(it.id)")
                if chooseLocation {
                    let panel = NSSavePanel()
                    panel.nameFieldStringValue = "\(base).\(ext)"
                    panel.canCreateDirectories = true
                    let resp = panel.runModal()
                    guard resp == .OK, let dest = panel.url else { return }
                    try data.write(to: dest, options: .atomic)
                    self.toast("已保存到 \(dest.lastPathComponent)")
                } else {
                    let dir = FileManager.default.urls(for: .downloadsDirectory, in: .userDomainMask).first
                        ?? FileManager.default.temporaryDirectory
                    var dest = dir.appendingPathComponent("\(base).\(ext)")
                    var n = 2
                    while FileManager.default.fileExists(atPath: dest.path) { dest = dir.appendingPathComponent("\(base) \(n).\(ext)"); n += 1 }
                    try data.write(to: dest, options: .atomic)
                    self.toast("已存到「下载」")
                }
            } catch {
                self?.toast((error as? GalleryError)?.message ?? "没下载成")
            }
        }
    }

    /// 打开本机图片文件或文件夹，直接进入全屏大图鉴赏模式（先同步关闭已有大图，并把原浏览流压入返回栈可恢复）。
    func openLocalImageURLs(_ urls: [URL]) {
        var collected: [GalleryItem] = []
        let fm = FileManager.default
        for u in urls where u.isFileURL {
            var isDir: ObjCBool = false
            if fm.fileExists(atPath: u.path, isDirectory: &isDir), isDir.boolValue {
                if let children = try? fm.contentsOfDirectory(at: u, includingPropertiesForKeys: nil, options: [.skipsHiddenFiles]) {
                    for child in children.sorted(by: { $0.lastPathComponent.localizedStandardCompare($1.lastPathComponent) == .orderedAscending }) {
                        if let it = GalleryItem(localFileURL: child) { collected.append(it) }
                    }
                }
            } else if let it = GalleryItem(localFileURL: u) {
                collected.append(it)
            }
        }
        guard !collected.isEmpty else {
            toast("未找到可打开的图片文件")
            return
        }
        // 同步关闭已有大图，杜绝异步关闭动画未结束导致 openViewer 静默失效的竞态
        if viewer != nil { viewer?.closeSync() }
        // 把原有浏览流压入 feedStack，用户可以按 Esc 或点「← 返回」恢复刚才刷到的流和滚动位置
        if !items.isEmpty && items.first?.source != "local" {
            pushFeedSnapshot()
        }
        cancelAllPrefetches()
        exitMultiSelect(refreshTiles: false)
        items = collected
        next = ""
        rebuildBar()
        reloadGridLayoutForExternalItems()
        openViewer(at: 0, quick: false)
    }

    private func reloadGridLayoutForExternalItems() {
        seen = Set(items.map(\.key))
        exhausted = true
        loading = false
        masonry.aspects = items.map(\.aspect)
        applyGridSnapshot()
        scroll.contentView.scroll(to: .zero)
        setStatus(nil, busy: false)
    }

    func isInTrash(_ it: GalleryItem) -> Bool {
        !it.isRemote && !it.localKey.isEmpty && trashed.contains(it.mineKind + ":" + it.localKey)
    }

    func deleteItem(_ index: Int) {
        guard let it = viewerItem(index), !it.isRemote else { return }
        if isInTrash(it) {
            setTrashed(index, on: false)
        } else if it.mineKind == "wall" {
            setTrashed(index, on: true)
        } else if ["atelier", "draw"].contains(it.mineKind) {
            permanentDelete(index)
        }
    }

    private var deletingKey: String?

    private func dismissInlineConfirm() {
        guard let bar = confirmBar else { return }
        confirmBar = nil
        NSAnimationContext.runAnimationGroup({ ctx in
            ctx.duration = GalleryMotion.quick
            bar.animator().alphaValue = 0
        }, completionHandler: { bar.removeFromSuperview() })
        if !isClosed { window?.makeFirstResponder(viewer ?? self) }
    }

    private func showInlineConfirm(title: String, detail: String, confirmTitle: String = "永久删除", onConfirm: @escaping () -> Void) {
        confirmBar?.removeFromSuperview()
        let bar = InlineConfirmBar(title: title, detail: detail, confirmTitle: confirmTitle)
        bar.frame = bounds
        bar.alphaValue = 0
        bar.onCancel = { [weak self] in self?.dismissInlineConfirm() }
        bar.onConfirm = { [weak self] in
            self?.dismissInlineConfirm()
            onConfirm()
        }
        addSubview(bar)
        confirmBar = bar
        bar.layoutSubtreeIfNeeded()
        window?.makeFirstResponder(bar)
        NSAnimationContext.runAnimationGroup { ctx in
            ctx.duration = GalleryMotion.quick
            bar.animator().alphaValue = 1
        }
    }

    /// 曲绘 / 画作永久删除：轻盈内联确认条确认后从箱庭彻底删除并调用 Google Photos API 移出「箱庭」相册
    func permanentDelete(_ index: Int) {
        guard let it = viewerItem(index), !it.isRemote, ["atelier", "draw"].contains(it.mineKind), deletingKey != it.key else { return }
        showInlineConfirm(
            title: "永久删除这张图？",
            detail: "会从箱庭彻底删除，并尝试移出谷歌相册「箱庭」相册",
            confirmTitle: "永久删除"
        ) { [weak self] in
            self?.executePermanentDelete(item: it)
        }
    }

    private func executePermanentDelete(item it: GalleryItem) {
        guard deletingKey != it.key else { return }
        let endpoint: String
        if it.mineKind == "atelier", let aid = it.atelierImageID {
            endpoint = "/api/atelier/images/\(aid)/delete"
        } else if let aid = it.atelierImageID {
            endpoint = "/api/atelier/images/\(aid)/delete"
        } else if !it.localKey.isEmpty {
            endpoint = "/api/nijika/drawings/\(it.localKey)/delete"
        } else {
            return
        }

        deletingKey = it.key
        Task { @MainActor [weak self] in
            defer { if self?.deletingKey == it.key { self?.deletingKey = nil } }
            do {
                let out = try await GalleryAPI.shared.json(endpoint, method: "POST", body: [:])
                guard let self else { return }
                let aid = it.atelierImageID
                let lkey = it.localKey
                self.seen.remove(it.key)
                self.mineWorks.removeAll { $0.key == it.key || (aid != nil && $0.atelierImageID == aid) }
                self.mineFeaturedSongArt.removeAll { $0.key == it.key || (aid != nil && $0.atelierImageID == aid) }
                self.mineDrawings.removeAll { $0.key == it.key || (aid != nil && $0.atelierImageID == aid) || (!lkey.isEmpty && $0.mineKind == "draw" && $0.localKey == lkey) }
                if it.isSongArt, self.mineSongArtTotal > 0 { self.mineSongArtTotal -= 1 }
                if let i = self.items.firstIndex(where: { $0.key == it.key }) {
                    self.items.remove(at: i)
                    self.masonry.aspects = self.items.map(\.aspect)
                    self.selected = self.items.isEmpty ? nil : min(i, self.items.count - 1)
                    self.applyGridSnapshot()
                    self.viewer?.handleItemRemoved(at: i, remainingCount: self.items.count)
                }
                let removed = (out["gphotos_removed"] as? Bool) ?? false
                let note = (out["gphotos_note"] as? String) ?? ""
                if removed {
                    self.toast("已永久删除，并已从谷歌相册「箱庭」移出")
                } else if !note.isEmpty {
                    self.toast("已在箱庭永久删除（谷歌相册未同步移出）")
                } else {
                    self.toast("已永久删除")
                }
            } catch {
                self?.toast((error as? GalleryError)?.message ?? "没删成")
            }
        }
    }

    /// 我的图：放进「已删除」/ 从里面恢复（服务器上只是做记号，图还在）
    private func setTrashed(_ index: Int, on: Bool) {
        guard let it = viewerItem(index), deletingKey != it.key else { return }
        deletingKey = it.key
        let key = it.mineKind + ":" + it.localKey
        Task { @MainActor [weak self] in
            defer { if self?.deletingKey == it.key { self?.deletingKey = nil } }
            do {
                _ = try await GalleryAPI.shared.json("/api/gallery/trash", method: on ? "POST" : "DELETE", body: ["kind": it.mineKind, "key": it.localKey])
                guard let self else { return }
                self.seen.remove(it.key)
                if on { self.trashed.insert(key) } else { self.trashed.remove(key) }
                let removedIdx = self.items.firstIndex(where: { $0.key == it.key })
                if let i = removedIdx {
                    self.items.remove(at: i)
                    self.masonry.aspects = self.items.map(\.aspect)
                    self.selected = self.items.isEmpty ? nil : min(i, self.items.count - 1)
                    self.applyGridSnapshot()
                }
                if self.cat["mine"] == "trash", self.trashed.isEmpty {
                    self.viewer?.closeImmediate()
                    self.cat["mine"] = "all"
                    self.rebuildBar()
                    self.reload()
                } else {
                    self.rebuildBar()
                    if let i = removedIdx {
                        self.viewer?.handleItemRemoved(at: i, remainingCount: self.items.count)
                    }
                }
                if on {
                    self.undoTrashStack.append((item: it, index: removedIdx ?? 0))
                    if self.undoTrashStack.count > 20 { self.undoTrashStack.removeFirst() }
                    self.toast("已移至「已删除」· 按 ⌘Z 可撤销", actionTitle: "撤销") { [weak self] in
                        self?.undoLastTrash()
                    }
                } else {
                    self.toast("已恢复")
                }
            } catch {
                self?.toast((error as? GalleryError)?.message ?? (on ? "没删成" : "没恢复成"))
            }
        }
    }

    @objc func undo(_ sender: Any?) {
        undoLastTrash()
    }

    func undoLastTrash() {
        guard let last = undoTrashStack.popLast() else {
            toast("没有可撤销的删除")
            return
        }
        let it = last.item
        let trashKey = it.mineKind + ":" + it.localKey
        Task { @MainActor [weak self] in
            do {
                _ = try await GalleryAPI.shared.json("/api/gallery/trash", method: "DELETE", body: ["kind": it.mineKind, "key": it.localKey])
                guard let self else { return }
                self.trashed.remove(trashKey)
                if self.source == "mine", self.cat["mine"] != "trash", !self.seen.contains(it.key) {
                    let insertIdx = min(max(0, last.index), self.items.count)
                    self.items.insert(it, at: insertIdx)
                    self.seen.insert(it.key)
                    self.masonry.aspects = self.items.map(\.aspect)
                    self.applyGridSnapshot()
                    self.viewer?.dataDidGrow()
                }
                self.rebuildBar()
                self.toast("已撤销删除")
            } catch {
                self?.undoTrashStack.append(last)
                self?.toast((error as? GalleryError)?.message ?? "撤销删除失败")
            }
        }
    }

    private func mute(_ patch: [String: Any], label: String) {
        viewer?.closeSync()
        setPref(patch, reload: false) { [weak self] in self?.toast("已屏蔽\(label)（设置里可以取消）") }
    }

    // MARK: 设置（存在箱庭，和网页版共用一份）

    private func setPref(_ patch: [String: Any], reload: Bool, then: (() -> Void)? = nil) {
        Task { @MainActor [weak self] in
            do {
                let out = try await GalleryAPI.shared.json("/api/gallery/prefs", method: "POST", body: patch)
                guard let self, let p = out["prefs"] as? [String: Any] else { return }
                self.prefs = GalleryPrefs(p)
                if !self.prefs.showSensitive, self.cat["pixiv"] == "r18" { self.cat["pixiv"] = "recommended" }
                self.applyColumns(animated: true)
                self.rebuildBar()
                if reload { self.reload() } else { self.dropHidden() }
                if let vc = self.activePopover?.contentViewController as? GalleryPopoverContentController {
                    vc.rebuild()
                }
                then?()
            } catch {
                self?.toast((error as? GalleryError)?.message ?? "没改成")
            }
        }
    }

    /// 不重新取：把眼前已经载入的里面该隐藏的拿掉，其余原地刷新
    private func dropHidden() {
        let inR18 = source == "pixiv" && cat["pixiv"] == "r18"
        let keep = items.filter { !prefs.hides($0, inR18: inR18) }
        if keep.count != items.count {
            items = keep
            masonry.aspects = items.map(\.aspect)
            selected = nil
            applyGridSnapshot()
        }
        refreshVisibleTiles()
    }

    private func barButton(_ title: String) -> BarButton? {
        barRows.flatMap(\.buttons).first { $0.title == title }
    }
    private func pop(_ menu: NSMenu, under title: String) {
        guard let b = barButton(title) else { return }
        menu.popUp(positioning: nil, at: NSPoint(x: 0, y: b.bounds.maxY + 10), in: b)
    }

    private func presentPopover(_ controller: GalleryPopoverContentController, under title: String) {
        if let existing = activePopover, existing.isShown {
            existing.performClose(nil)
            activePopover = nil
        }
        guard let anchor = barButton(title) else { return }
        let pop = NSPopover()
        pop.behavior = .transient
        pop.animates = true
        pop.appearance = GalleryTheme.appearance
        pop.contentViewController = controller
        activePopover = pop
        pop.show(relativeTo: anchor.bounds, of: anchor, preferredEdge: .maxY)
    }

    private func showSettings() {
        let controller = GalleryPopoverContentController(
            title: "显示与浏览设置",
            width: 368,
            sections: { [weak self] in
                guard let self else { return [] }
                var secs: [GalleryPopoverContentController.Section] = []

                // 1. 每行几张
                var colOpts: [GalleryPopoverContentController.ChipOption] = [
                    .init("自动", active: self.columnsOverride == 0 && self.prefs.columns == 0) { [weak self] in self?.pickColumns(0) },
                ]
                for n in 3...8 {
                    colOpts.append(.init("\(n) 列", active: self.columns == n && (self.columnsOverride > 0 || self.prefs.columns > 0)) { [weak self] in
                        self?.pickColumns(n)
                    })
                }
                secs.append(.init(title: "瀑布流列数", options: colOpts))

                // 2. 浏览与角标偏好（连续多选不自动关闭）
                secs.append(.init(title: "显示与手势", options: [
                    .init("隐藏 AI", active: self.prefs.hideAI) { [weak self] in
                        guard let self else { return }
                        self.prefs.hideAI.toggle()
                        self.setPref(["hide_ai": self.prefs.hideAI], reload: true)
                    },
                    .init("显示敏感内容", active: self.prefs.showSensitive) { [weak self] in
                        guard let self else { return }
                        self.prefs.showSensitive.toggle()
                        self.setPref(["show_sensitive": self.prefs.showSensitive], reload: true)
                    },
                    .init("AI 角标", active: self.prefs.badgeAI) { [weak self] in
                        guard let self else { return }
                        self.prefs.badgeAI.toggle()
                        self.setPref(["badge_ai": self.prefs.badgeAI], reload: false)
                    },
                    .init("收藏角标", active: self.prefs.badgeSaved) { [weak self] in
                        guard let self else { return }
                        self.prefs.badgeSaved.toggle()
                        self.setPref(["badge_saved": self.prefs.badgeSaved], reload: false)
                    },
                    .init("双击收藏", active: self.prefs.dblFav) { [weak self] in
                        guard let self else { return }
                        self.prefs.dblFav.toggle()
                        self.setPref(["dbl_fav": self.prefs.dblFav], reload: false)
                    },
                    .init("pixiv 私密收藏", active: self.prefs.privateFav) { [weak self] in
                        guard let self else { return }
                        self.prefs.privateFav.toggle()
                        self.setPref(["private_fav": self.prefs.privateFav], reload: false)
                    },
                ]))

                // 3. 多图阅读模式
                let modes: [(String, String)] = [
                    ("hlist", "左右连续"), ("scroll", "上下连续"),
                    ("ltr", "单页翻"), ("rtl", "日漫单页"),
                    ("double", "双页"), ("double_rtl", "日漫双页"),
                ]
                var readerOpts = modes.map { id, label in
                    GalleryPopoverContentController.ChipOption(label, active: self.prefs.readerMode == id) { [weak self] in
                        self?.prefs.readerMode = id
                        self?.setPref(["reader_mode": id], reload: false)
                    }
                }
                readerOpts.append(.init("封面单页", active: self.prefs.readerFirstAlone) { [weak self] in
                    guard let self else { return }
                    self.prefs.readerFirstAlone.toggle()
                    self.setPref(["reader_first_alone": self.prefs.readerFirstAlone], reload: false)
                })
                secs.append(.init(title: "多图阅读方式", options: readerOpts))

                // 4. 页间距与自动翻页
                var spacingOpts: [GalleryPopoverContentController.ChipOption] = [
                    ("none", "无缝"), ("small", "细缝"), ("large", "宽缝"),
                ].map { id, label in
                    .init(label, active: self.prefs.readerGap == id) { [weak self] in
                        self?.prefs.readerGap = id
                        self?.setPref(["reader_gap": id], reload: false)
                    }
                }
                for sec in ["2", "3", "5", "8"] {
                    spacingOpts.append(.init("自动 \(sec)s", active: self.prefs.readerAuto == sec) { [weak self] in
                        self?.prefs.readerAuto = sec
                        self?.setPref(["reader_auto": sec], reload: false)
                    })
                }
                secs.append(.init(title: "页间距与自动翻页（按 A）", options: spacingOpts))

                // 5. 已屏蔽列表（轻点即取消屏蔽）
                if !self.prefs.mutedAuthorList.isEmpty || !self.prefs.mutedTags.isEmpty || !self.prefs.mutedWorks.isEmpty {
                    var mutedOpts: [GalleryPopoverContentController.ChipOption] = []
                    for a in self.prefs.mutedAuthorList {
                        mutedOpts.append(.init("作者 \(a.name) ×") { [weak self] in
                            guard let self else { return }
                            let nextList = self.prefs.mutedAuthorList.filter { $0.id != a.id }
                            self.prefs.mutedAuthorList = nextList
                            self.setPref(["muted_authors": nextList.map { ["id": $0.id, "name": $0.name] }], reload: true)
                        })
                    }
                    for t in self.prefs.mutedTags.sorted() {
                        mutedOpts.append(.init("#\(t) ×") { [weak self] in
                            guard let self else { return }
                            self.prefs.mutedTags.remove(t)
                            self.setPref(["muted_tags": Array(self.prefs.mutedTags)], reload: true)
                        })
                    }
                    if !self.prefs.mutedWorks.isEmpty {
                        mutedOpts.append(.init("清空 \(self.prefs.mutedWorks.count) 件屏蔽作品") { [weak self] in
                            self?.prefs.mutedWorks.removeAll()
                            self?.setPref(["muted_works": [String]()], reload: true)
                        })
                    }
                    secs.append(.init(title: "已屏蔽（轻点取消）", options: mutedOpts))
                }
                return secs
            },
            footerActions: { [weak self] in
                guard let self else { return [] }
                var links: [GalleryPopoverContentController.ActionLink] = []
                if !self.trashed.isEmpty || self.cat["mine"] == "trash" {
                    let inBin = self.source == "mine" && self.cat["mine"] == "trash"
                    links.append(.init(
                        title: inBin ? "退出已删除" : "已删除（\(self.trashed.count)）",
                        symbol: inBin ? "arrow.uturn.backward" : "trash",
                        active: inBin
                    ) { [weak self] in
                        guard let self else { return }
                        self.activePopover?.performClose(nil)
                        self.source = "mine"
                        self.query["mine"] = ""
                        self.cat["mine"] = inBin ? "all" : "trash"
                        self.rebuildBar()
                        self.reload()
                    })
                }
                if self.chromeMode == .standalone {
                    links.append(.init(
                        title: self.multiSelectMode ? "退出多选整理" : "多选批量整理（也可 ⌘ 点选）",
                        symbol: self.multiSelectMode ? "checkmark.circle.fill" : "checkmark.circle",
                        active: self.multiSelectMode
                    ) { [weak self] in
                        guard let self else { return }
                        self.activePopover?.performClose(nil)
                        if self.multiSelectMode { self.exitMultiSelect() }
                        else { self.enterMultiSelect() }
                    })
                    links.append(.init(title: "导入本机图片到画作…", symbol: "square.and.arrow.down.on.square", active: false) { [weak self] in
                        self?.activePopover?.performClose(nil)
                        self?.promptImportToAtelier()
                    })
                }
                if self.onOpenGlobalSettings != nil {
                    links.append(.init(title: "箱庭全局设置…", symbol: "gearshape", active: false) { [weak self] in
                        self?.activePopover?.performClose(nil)
                        self?.onOpenGlobalSettings?()
                    })
                }
                return links
            }
        )
        presentPopover(controller, under: "显示设置")
    }

    func openSettingsFromShortcut() {
        if viewer != nil { viewer?.closeSync() }
        let wasHidden = barHidden
        setBarHidden(false)
        if wasHidden {
            DispatchQueue.main.asyncAfter(deadline: .now() + GalleryMotion.move + 0.02) { [weak self] in
                self?.showSettings()
            }
        } else {
            showSettings()
        }
    }

    private func triggerWallpaper(primary: String, fallback: String, allScreens: Bool) {
        if allScreens {
            if let cb = onWallpaperAllScreensWithFallback {
                cb(primary, fallback)
            } else {
                onWallpaperAllScreens?(primary)
            }
        } else {
            if let cb = onWallpaperWithFallback {
                cb(primary, fallback)
            } else {
                onWallpaper?(primary)
            }
        }
    }

    func setAsWallpaper(_ index: Int) {
        guard let it = viewerItem(index) else { return }
        setAsWallpaper(item: it, page: 0)
    }

    func setAsWallpaper(item it: GalleryItem, page: Int = 0) {
        if chromeMode == .standalone {
            let target: String
            let fallback: String
            if it.isRemote {
                target = it.fullURL(page: page)
                fallback = page == 0 ? it.fullFallback : ""
            } else if it.mineKind == "wall" {
                target = it.full.isEmpty ? it.localSrc : it.full
                fallback = it.fullFallback.isEmpty ? it.localSrc : it.fullFallback
            } else {
                target = it.full.isEmpty ? it.localSrc : it.full
                fallback = it.fullFallback.isEmpty ? it.localSrc : it.fullFallback
            }
            guard !target.isEmpty else { return }
            triggerWallpaper(primary: target, fallback: fallback, allScreens: false)
            return
        }
        guard !it.isRemote else { return }
        if it.mineKind == "wall" {
            let src = it.localSrc.hasPrefix("/static/") ? it.localSrc : it.full
            onWallpaper?(src)
        } else if it.mineKind == "atelier", let aid = it.atelierImageID {
            Task { @MainActor [weak self] in
                do {
                    let out = try await GalleryAPI.shared.json("/api/atelier/images/\(aid)/mount", method: "POST", body: [:])
                    if let u = out["url"] as? String, !u.isEmpty { self?.onWallpaper?(u) }
                    else { self?.toast("已用作背景") }
                } catch {
                    self?.toast((error as? GalleryError)?.message ?? "没挂上壁纸")
                }
            }
        } else if it.mineKind == "draw", !it.localKey.isEmpty {
            Task { @MainActor [weak self] in
                do {
                    let out = try await GalleryAPI.shared.json("/api/nijika/drawings/\(it.localKey)/mount", method: "POST", body: [:])
                    if let u = out["url"] as? String, !u.isEmpty { self?.onWallpaper?(u) }
                    else { self?.toast("已用作背景") }
                } catch {
                    self?.toast((error as? GalleryError)?.message ?? "没挂上壁纸")
                }
            }
        }
    }

    private func pickColumns(_ n: Int) {
        columnsOverride = 0
        UserDefaults.standard.set(0, forKey: "galleryNativeColumns")
        setPref(["columns": n], reload: false)
    }

    private func showSearchFilter() {
        let controller = GalleryPopoverContentController(
            title: "搜索筛选",
            width: 348,
            resetTitle: "重置",
            onReset: { [weak self] in
                guard let self else { return }
                self.searchOpts = ["target": "tag", "sort": "popular_desc", "since": "", "min_bm": "", "no_ai": ""]
                self.rebuildBar()
                self.reload()
            },
            sections: { [weak self] in
                guard let self else { return [] }
                func makeSection(_ title: String, key: String, choices: [(String, String)]) -> GalleryPopoverContentController.Section {
                    .init(title: title, options: choices.map { val, label in
                        .init(label, active: (self.searchOpts[key] ?? "") == val) { [weak self] in
                            self?.searchOpts[key] = val
                            self?.rebuildBar()
                            self?.reload()
                        }
                    })
                }
                return [
                    makeSection("匹配范围", key: "target", choices: [("tag", "标签部分一致"), ("exact", "标签完全一致"), ("text", "标题与简介")]),
                    makeSection("排序", key: "sort", choices: [("popular_desc", "最受欢迎"), ("date_desc", "最新"), ("date_asc", "最早")]),
                    makeSection("发布时间", key: "since", choices: [("", "不限"), ("1d", "一天内"), ("1w", "一周内"), ("1m", "一月内"), ("6m", "半年内"), ("1y", "一年内")]),
                    makeSection("最少收藏", key: "min_bm", choices: [("", "不限"), ("100", "100+"), ("500", "500+"), ("1000", "1000+"), ("5000", "5000+"), ("10000", "10000+")]),
                    .init(title: "过滤", options: [
                        .init("过滤 AI 作品", active: self.searchOpts["no_ai"] == "1") { [weak self] in
                            self?.searchOpts["no_ai"] = self?.searchOpts["no_ai"] == "1" ? "" : "1"
                            self?.rebuildBar()
                            self?.reload()
                        },
                    ]),
                ]
            }
        )
        presentPopover(controller, under: "筛选")
    }

    // MARK: 搜索

    private func openSearch() {
        guard search == nil, viewer == nil else { return }
        activePopover?.performClose(nil)
        let prefix = source + ":"
        let recents = prefs.recentSearches.filter { $0.hasPrefix(prefix) }.map { String($0.dropFirst(prefix.count)) }.reversed()
        let placeholder = source == "mine" ? "搜全部壁纸、画作、曲绘…" : (source == "pixiv" ? "搜 pixiv 作品、标签" : "搜拼趣灵感")
        let initial = query[source] ?? ""
        let p = SearchPanel(source: source, placeholder: placeholder, text: initial, recents: Array(recents))
        p.frame = bounds
        p.onSubmit = { [weak self] q, exact in
            guard let self else { return }
            if self.source == "pixiv" { self.searchOpts["target"] = exact ? "exact" : "tag" }
            self.runSearch(q, pushHistory: true)
        }
        p.onDeleteRecent = { [weak self] item in
            guard let self else { return }
            let key = self.source + ":" + item
            self.prefs.recentSearches.removeAll { $0 == key }
            let list = self.prefs.recentSearches
            Task { _ = try? await GalleryAPI.shared.json("/api/gallery/prefs", method: "POST", body: ["recent_searches": list]) }
        }
        p.onCancel = { [weak self] in self?.closeSearch() }
        p.alphaValue = 0
        addSubview(p)
        search = p
        p.layoutSubtreeIfNeeded()
        p.focus()
        NSAnimationContext.runAnimationGroup { $0.duration = 0.14; p.animator().alphaValue = 1 }
    }

    private func closeSearch() {
        guard let p = search else { return }
        search = nil
        if !isClosed { window?.makeFirstResponder(viewer ?? self) }
        NSAnimationContext.runAnimationGroup({ $0.duration = 0.12; p.animator().alphaValue = 0 }, completionHandler: { p.removeFromSuperview() })
    }

    private func runSearch(_ q: String, pushHistory: Bool = true) {
        closeSearch()
        if pushHistory, cat[source] != "search" || query[source] != q {
            pushFeedSnapshot()
        }
        query[source] = q
        cat[source] = "search"
        rebuildBar()
        reload()
        // 和网页版共用「最近搜过」
        let key = source + ":" + q
        prefs.recentSearches = prefs.recentSearches.filter { $0 != key } + [key]
        let list = prefs.recentSearches
        Task { _ = try? await GalleryAPI.shared.json("/api/gallery/prefs", method: "POST", body: ["recent_searches": list]) }
    }

    // MARK: 多选批量整理（收藏 / 删除 / 导出 / Shift 区间连选）

    private func enterMultiSelect() {
        multiSelectMode = true
        lastMultiSelectIndex = nil
        syncVisibleMultiSelectState()
        updateSelectionBar()
    }

    private func syncVisibleMultiSelectState() {
        for ip in grid.indexPathsForVisibleItems() where ip.item < items.count {
            let key = items[ip.item].key
            if let tv = (grid.item(at: ip) as? TileItem)?.tile {
                tv.inMultiSelect = multiSelectMode
                tv.multiSelected = multiSelectMode && selectedKeys.contains(key)
            }
        }
    }

    private func toggleMultiSelect(at index: Int, extendRange: Bool = false) {
        guard index >= 0, index < items.count else { return }
        let entering = !multiSelectMode
        multiSelectMode = true
        if extendRange, let anchor = lastMultiSelectIndex, anchor >= 0, anchor < items.count {
            let lo = min(anchor, index)
            let hi = max(anchor, index)
            for i in lo...hi {
                selectedKeys.insert(items[i].key)
            }
        } else {
            let key = items[index].key
            if selectedKeys.contains(key) {
                selectedKeys.remove(key)
            } else {
                selectedKeys.insert(key)
            }
            lastMultiSelectIndex = index
        }
        if entering {
            syncVisibleMultiSelectState()
        } else if extendRange {
            syncVisibleMultiSelectState()
        } else {
            tile(at: index)?.inMultiSelect = true
            tile(at: index)?.multiSelected = selectedKeys.contains(items[index].key)
        }
        if selectedKeys.isEmpty {
            exitMultiSelect()
        } else {
            updateSelectionBar()
        }
    }

    private func toggleSelectAll() {
        guard !items.isEmpty else { return }
        if selectedKeys.count == items.count {
            selectedKeys.removeAll()
        } else {
            selectedKeys = Set(items.map(\.key))
        }
        syncVisibleMultiSelectState()
        updateSelectionBar()
    }

    private func exitMultiSelect(refreshTiles: Bool = true) {
        let wasActive = multiSelectMode || !selectedKeys.isEmpty
        multiSelectMode = false
        selectedKeys.removeAll()
        lastMultiSelectIndex = nil
        selectionBar?.removeFromSuperview()
        selectionBar = nil
        selectionLabel = nil
        if refreshTiles && wasActive {
            for ip in grid.indexPathsForVisibleItems() {
                if let tv = (grid.item(at: ip) as? TileItem)?.tile {
                    tv.inMultiSelect = false
                    tv.multiSelected = false
                }
            }
        }
    }

    private func updateSelectionBar() {
        selectionBar?.removeFromSuperview()
        selectionBar = nil
        selectionLabel = nil
        guard multiSelectMode else { return }

        let chosen = items.filter { selectedKeys.contains($0.key) }
        let hasRemote = chosen.contains(where: \.isRemote)
        let hasMineDeletable = chosen.contains { !$0.isRemote && ["wall", "atelier", "draw"].contains($0.mineKind) }
        let allSelected = !items.isEmpty && selectedKeys.count == items.count

        let cap = GlassCapsule()
        let label = NSTextField(labelWithString: "已选 \(selectedKeys.count) 张")
        label.font = .monospacedDigitSystemFont(ofSize: 13, weight: .semibold)
        label.textColor = GalleryTheme.textPrimary
        cap.addSubview(label)

        let selectAllBtn = BarButton(allSelected ? "取消全选" : "全选") { [weak self] in self?.toggleSelectAll() }
        cap.addSubview(selectAllBtn)

        if hasRemote {
            let favBtn = BarButton("批量收藏", symbol: "heart", showsTitleWithSymbol: true) { [weak self] in self?.batchFavoriteSelected() }
            cap.addSubview(favBtn)
        }
        if hasMineDeletable {
            let delBtn = BarButton("批量删除", symbol: "trash", showsTitleWithSymbol: true) { [weak self] in self?.batchDeleteSelected() }
            delBtn.tint = GalleryTheme.destructiveText
            cap.addSubview(delBtn)
        }
        let exportBtn = BarButton("批量导出…") { [weak self] in self?.batchExportSelected() }
        exportBtn.isOn = !chosen.isEmpty
        cap.addSubview(exportBtn)

        let cancelBtn = BarButton("完成") { [weak self] in self?.exitMultiSelect() }
        cap.addSubview(cancelBtn)

        addSubview(cap)
        selectionBar = cap
        selectionLabel = label
        layoutSelectionBar()
    }

    private func batchFavoriteSelected() {
        let chosen = items.filter { selectedKeys.contains($0.key) && $0.isRemote && !$0.faved }
        guard !chosen.isEmpty else {
            toast("所选作品均已收藏")
            return
        }
        exitMultiSelect()
        toast("正在收藏 \(chosen.count) 件作品…")
        let priv = prefs.privateFav
        Task { @MainActor [weak self] in
            guard let self else { return }
            var okCount = 0
            for it in chosen {
                do {
                    _ = try await GalleryAPI.shared.json(
                        "/api/gallery/fav",
                        method: "POST",
                        body: ["source": it.source, "id": it.id, "fav": true, "private": priv]
                    )
                    if let i = self.items.firstIndex(where: { $0.key == it.key }) {
                        self.items[i].faved = true
                        self.tile(at: i)?.configure(self.items[i], prefs: self.prefs, widthPt: self.masonry.columnWidth, scale: self.window?.backingScaleFactor ?? 2)
                    }
                    okCount += 1
                } catch {}
            }
            self.toast(okCount == chosen.count ? "已收藏 \(okCount) 件作品" : "已收藏 \(okCount)/\(chosen.count) 件作品")
        }
    }

    private func batchDeleteSelected() {
        let chosen = items.filter { selectedKeys.contains($0.key) && !$0.isRemote && ["wall", "atelier", "draw"].contains($0.mineKind) }
        guard !chosen.isEmpty else { return }
        let permanentItems = chosen.filter { ["atelier", "draw"].contains($0.mineKind) }
        let trashItems = chosen.filter { $0.mineKind == "wall" }
        let detailText: String
        if !permanentItems.isEmpty && !trashItems.isEmpty {
            detailText = "\(trashItems.count) 张壁纸移至已删除，\(permanentItems.count) 张画作/曲绘将永久删除"
        } else if !permanentItems.isEmpty {
            detailText = "将永久删除 \(permanentItems.count) 张画作/曲绘，并尝试移出谷歌相册「箱庭」"
        } else {
            detailText = "将 \(trashItems.count) 张壁纸移至「已删除」，可随时恢复"
        }
        showInlineConfirm(
            title: "删除选中的 \(chosen.count) 张图片？",
            detail: detailText,
            confirmTitle: permanentItems.isEmpty ? "移至已删除" : "确认删除"
        ) { [weak self] in
            guard let self else { return }
            self.exitMultiSelect()
            Task { @MainActor [weak self] in
                guard let self else { return }
                var removedKeys = Set<String>()
                for it in trashItems {
                    if (try? await GalleryAPI.shared.json("/api/gallery/trash", method: "POST", body: ["kind": it.mineKind, "key": it.localKey])) != nil {
                        self.trashed.insert(it.mineKind + ":" + it.localKey)
                        removedKeys.insert(it.key)
                    }
                }
                for it in permanentItems {
                    let endpoint: String?
                    if let aid = it.atelierImageID { endpoint = "/api/atelier/images/\(aid)/delete" }
                    else if !it.localKey.isEmpty { endpoint = "/api/nijika/drawings/\(it.localKey)/delete" }
                    else { endpoint = nil }
                    if let endpoint, (try? await GalleryAPI.shared.json(endpoint, method: "POST", body: [:])) != nil {
                        removedKeys.insert(it.key)
                        let aid = it.atelierImageID
                        let lkey = it.localKey
                        self.mineWorks.removeAll { $0.key == it.key || (aid != nil && $0.atelierImageID == aid) }
                        self.mineFeaturedSongArt.removeAll { $0.key == it.key || (aid != nil && $0.atelierImageID == aid) }
                        self.mineDrawings.removeAll { $0.key == it.key || (aid != nil && $0.atelierImageID == aid) || (!lkey.isEmpty && $0.mineKind == "draw" && $0.localKey == lkey) }
                    }
                }
                if !removedKeys.isEmpty {
                    self.items.removeAll { removedKeys.contains($0.key) }
                    self.seen.subtract(removedKeys)
                    self.masonry.aspects = self.items.map(\.aspect)
                    self.applyGridSnapshot()
                    self.rebuildBar()
                    self.toast("已删除 \(removedKeys.count) 张图片")
                } else {
                    self.toast("删除失败，请稍后重试")
                }
            }
        }
    }

    private func layoutSelectionBar() {
        guard let cap = selectionBar, let label = selectionLabel else { return }
        label.sizeToFit()
        let buttons = cap.subviews.compactMap { $0 as? BarButton }
        let pad: CGFloat = 14
        let gap: CGFloat = 8
        let buttonsW = buttons.reduce(CGFloat(0)) { $0 + $1.fittingWidth } + CGFloat(max(0, buttons.count - 1)) * gap
        let totalW = pad + label.frame.width + 14 + buttonsW + 8
        let h: CGFloat = 40
        cap.frame = NSRect(x: (bounds.width - totalW) / 2, y: bounds.height - h - 22, width: totalW, height: h)
        label.frame = NSRect(x: pad, y: (h - label.frame.height) / 2, width: label.frame.width, height: label.frame.height)
        var bx = label.frame.maxX + 14
        for b in buttons {
            let bw = b.fittingWidth
            b.frame = NSRect(x: bx, y: (h - BarButton.height) / 2, width: bw, height: BarButton.height)
            bx += bw + gap
        }
    }

    private func batchExportSelected() {
        let chosen = items.filter { selectedKeys.contains($0.key) }
        guard !chosen.isEmpty else {
            toast("请先点选要导出的图片")
            return
        }
        let panel = NSOpenPanel()
        panel.title = "选择导出文件夹"
        panel.prompt = "导出到此处"
        panel.canChooseFiles = false
        panel.canChooseDirectories = true
        panel.canCreateDirectories = true
        panel.allowsMultipleSelection = false
        guard panel.runModal() == .OK, let destDir = panel.url else { return }
        exitMultiSelect()
        toast("正在导出 \(chosen.count) 张原图…")
        Task { @MainActor [weak self] in
            guard let self else { return }
            var saved = 0
            for it in chosen {
                let path = !it.ugoira.isEmpty ? it.ugoira : it.fullURL(page: 0)
                let fb = it.ugoira.isEmpty ? it.fullFallback : ""
                guard let url = GalleryAPI.shared.url(path) else { continue }
                guard let (data, http) = try? await self.fetchImageBytes(for: url, fallbackPath: fb) else { continue }
                let mime = http?.value(forHTTPHeaderField: "Content-Type") ?? "image/jpeg"
                var ext = url.isFileURL
                    ? (url.pathExtension.isEmpty ? "jpg" : url.pathExtension.lowercased())
                    : (mime.split(separator: ";")[0].split(separator: "/").last.map(String.init) ?? "jpg")
                if ext == "jpeg" { ext = "jpg" }
                let safeTitle = it.title.trimmingCharacters(in: .whitespacesAndNewlines)
                    .replacingOccurrences(of: "/", with: "_")
                    .replacingOccurrences(of: ":", with: "_")
                let base = it.source == "local" && !safeTitle.isEmpty
                    ? safeTitle
                    : (it.isRemote ? "\(it.source)_\(it.id)" : "箱庭_\(it.id)")
                var dest = destDir.appendingPathComponent("\(base).\(ext)")
                var n = 2
                while FileManager.default.fileExists(atPath: dest.path) {
                    dest = destDir.appendingPathComponent("\(base) \(n).\(ext)")
                    n += 1
                }
                if (try? data.write(to: dest, options: .atomic)) != nil {
                    saved += 1
                }
            }
            self.toast(saved == chosen.count ? "已导出 \(saved) 张图片" : "已导出 \(saved)/\(chosen.count) 张图片")
        }
    }

    func promptImportToAtelier() {
        let panel = NSOpenPanel()
        panel.title = "选择要导入到画作的图片"
        panel.prompt = "导入"
        panel.allowsMultipleSelection = true
        panel.canChooseFiles = true
        panel.canChooseDirectories = false
        panel.allowedContentTypes = [.jpeg, .png, .webP]
        guard panel.runModal() == .OK, !panel.urls.isEmpty else { return }
        importLocalImagesToAtelier(panel.urls)
    }

    func importLocalImagesToAtelier(_ urls: [URL]) {
        let valid = urls.filter { $0.isFileURL }
        guard !valid.isEmpty else { return }
        guard let endpoint = GalleryAPI.shared.url("/api/atelier/import") else { return }
        toast("正在导入 \(valid.count) 张图片到画作…")
        Task { @MainActor [weak self] in
            guard let self else { return }
            var imported = 0
            let baseStr = GalleryAPI.shared.effectiveBaseURL.absoluteString.trimmingCharacters(in: CharacterSet(charactersIn: "/"))
            for fileURL in valid {
                guard let raw = try? Data(contentsOf: fileURL), !raw.isEmpty else { continue }
                var req = GalleryAPI.shared.authorizedRequest(for: endpoint)
                req.httpMethod = "POST"
                req.setValue("application/octet-stream", forHTTPHeaderField: "Content-Type")
                req.setValue(baseStr, forHTTPHeaderField: "Origin")
                req.setValue(baseStr + "/", forHTTPHeaderField: "Referer")
                req.httpBody = raw
                if let (_, resp) = try? await GalleryAPI.shared.session.data(for: req),
                   let http = resp as? HTTPURLResponse,
                   (200..<300).contains(http.statusCode) {
                    imported += 1
                }
            }
            if imported > 0 {
                self.mineWorksLoaded = false
                if self.source == "mine", ["all", "works"].contains(self.cat["mine"] ?? "all") {
                    self.reload()
                }
                self.toast("已导入 \(imported) 张图片到画作")
            } else {
                self.toast("导入失败，请确认已登录且为 jpg/png/webp 图片")
            }
        }
    }

    // MARK: 提示

    func toast(_ text: String, actionTitle: String? = nil, action: (() -> Void)? = nil) {
        toastView?.removeFromSuperview()
        let c = GlassCapsule()
        let label = NSTextField(labelWithString: text)
        label.font = .systemFont(ofSize: 13, weight: .medium)
        label.textColor = GalleryTheme.textPrimary
        label.sizeToFit()
        label.frame.origin = NSPoint(x: 16, y: (36 - label.frame.height) / 2)
        c.addSubview(label)
        var totalW = label.frame.width + 32
        if let actionTitle, let action {
            let btn = BarButton(actionTitle) { [weak c] in
                c?.removeFromSuperview()
                action()
            }
            btn.isOn = true
            let bw = btn.fittingWidth
            btn.frame = NSRect(x: label.frame.maxX + 10, y: (36 - BarButton.height) / 2, width: bw, height: BarButton.height)
            c.addSubview(btn)
            totalW = btn.frame.maxX + 6
        }
        c.frame.size = NSSize(width: totalW, height: 36)
        c.alphaValue = 0
        addSubview(c)
        toastView = c
        layoutToast()
        NSAnimationContext.runAnimationGroup { $0.duration = 0.16; c.animator().alphaValue = 1 }
        let hold: TimeInterval = actionTitle != nil ? 4.0 : 1.8
        DispatchQueue.main.asyncAfter(deadline: .now() + hold) { [weak self, weak c] in
            guard let c, c.superview != nil else { return }
            NSAnimationContext.runAnimationGroup({ $0.duration = 0.3; c.animator().alphaValue = 0 }, completionHandler: {
                c.removeFromSuperview()
                if self?.toastView === c { self?.toastView = nil }
            })
        }
    }
    private func layoutToast() {
        guard let c = toastView else { return }
        let bottomPad: CGFloat = (confirmBar != nil) ? 92 : ((selectionBar != nil) ? 72 : 28)
        c.frame.origin = NSPoint(x: (bounds.width - c.frame.width) / 2, y: bounds.height - 36 - bottomPad)
    }

    // MARK: 键盘、触控板

    override func updateTrackingAreas() {
        super.updateTrackingAreas()
        trackingAreas.forEach(removeTrackingArea)
        addTrackingArea(NSTrackingArea(rect: bounds, options: [.mouseMoved, .activeInKeyWindow, .inVisibleRect], owner: self))
    }
    override func mouseMoved(with event: NSEvent) {
        if viewer == nil, convert(event.locationInWindow, from: nil).y < topInset + 64 { setBarHidden(false) }
    }

    override func magnify(with event: NSEvent) {
        guard viewer == nil else { return }
        // 捏合调网格疏密：张开图变大（列少），捏拢图变小（列多）
        if event.phase == .began { pinch = 0 }
        pinch += event.magnification
        if pinch > 0.22 { pinch = 0; setColumns(columns - 1) }
        else if pinch < -0.22 { pinch = 0; setColumns(columns + 1) }
    }

    /// 当前快捷键作用的条目：优先键盘选框，其次鼠标悬停的格子
    private func activeShortcutIndex() -> Int? {
        if showRing, let s = selected, s < items.count { return s }
        if let win = window {
            let pt = grid.convert(win.mouseLocationOutsideOfEventStream, from: nil)
            if let ip = grid.indexPathForItem(at: pt), ip.item < items.count { return ip.item }
        }
        if let s = selected, s < items.count { return s }
        return nil
    }

    private func popItemMenu(for index: Int) {
        let menu = itemMenu(for: index, page: 0)
        guard !menu.items.isEmpty else { return }
        if let f = viewerTileFrame(index, reveal: true) {
            menu.popUp(positioning: nil, at: NSPoint(x: f.minX + 12, y: f.minY + 12), in: self)
        } else {
            menu.popUp(positioning: nil, at: NSPoint(x: bounds.midX, y: bounds.midY), in: self)
        }
    }

    override func performKeyEquivalent(with event: NSEvent) -> Bool {
        guard window?.firstResponder === self else {
            return super.performKeyEquivalent(with: event)
        }
        let mods = event.modifierFlags.intersection(.deviceIndependentFlagsMask)
        if mods == [.command, .shift], event.charactersIgnoringModifiers?.lowercased() == "l" {
            if let toggle = onToggleAppearance {
                toggle()
            } else {
                setAppearance(light: !GalleryTheme.isLight)
            }
            return true
        }
        if mods == [.command, .shift], event.charactersIgnoringModifiers?.lowercased() == "m" {
            guard chromeMode == .standalone, onOpenManga != nil else { return super.performKeyEquivalent(with: event) }
            onOpenManga?()
            return true
        }
        guard mods == .command else {
            return super.performKeyEquivalent(with: event)
        }
        if event.keyCode == 51 || event.keyCode == 117 {
            if let idx = activeShortcutIndex() { deleteItem(idx); return true }
            return false
        }
        switch event.charactersIgnoringModifiers?.lowercased() {
        case "k":
            guard chromeMode == .embeddedShell else { return super.performKeyEquivalent(with: event) }
            onSummonChat?(); return true
        case "/":
            guard chromeMode == .embeddedShell else { return super.performKeyEquivalent(with: event) }
            onOpenCellar?(); return true
        case "r":
            guard chromeMode == .standalone else { return super.performKeyEquivalent(with: event) }
            reloadFeed(); return true
        case "=", "+": setColumns(columns - 1); return true
        case "-": setColumns(columns + 1); return true
        case "0":
            columnsOverride = 0
            UserDefaults.standard.set(0, forKey: "galleryNativeColumns")
            applyColumns(animated: true)
            return true
        case "a":
            if multiSelectMode { toggleSelectAll(); return true }
            return super.performKeyEquivalent(with: event)
        case "c":
            if let idx = activeShortcutIndex(), let it = viewerItem(idx) {
                copyImage(item: it, page: 0, preview: viewerTileImage(idx))
                return true
            }
            return false
        case "z":
            undoLastTrash()
            return true
        case "f": openSearch(); return true
        case ",": openSettingsFromShortcut(); return true
        case "s":
            if let idx = activeShortcutIndex() { download(idx, page: 0); return true }
            return false
        case "i":
            if let idx = activeShortcutIndex() { popItemMenu(for: idx); return true }
            return false
        default: return super.performKeyEquivalent(with: event)
        }
    }

    override func keyDown(with event: NSEvent) {
        guard !isClosed, viewer == nil else { return }
        let mods = event.modifierFlags.intersection(.deviceIndependentFlagsMask).subtracting([.numericPad, .function])
        guard mods.isEmpty || mods == .shift else { return super.keyDown(with: event) }
        switch event.keyCode {
        case 53:                                              // Esc：先退出多选，再退返回栈，旧壳下才关看图
            if multiSelectMode { exitMultiSelect() }
            else if !feedStack.isEmpty { popFeedSnapshot() }
            else if chromeMode == .embeddedShell { onClose?() }
        case 51, 117:                                         // 防误删：不再单按裸 ⌫ 静默删除
            if let idx = activeShortcutIndex(), let it = viewerItem(idx), !it.isRemote {
                toast("按 ⌘⌫ 删除")
            }
        case 123:
            if chromeMode == .embeddedShell { onStepPosture?(-1) } else { move(dx: -1, dy: 0) }
        case 124:
            if chromeMode == .embeddedShell { onStepPosture?(1) } else { move(dx: 1, dy: 0) }
        case 125: move(dx: 0, dy: 1)
        case 126: move(dx: 0, dy: -1)
        case 36, 76: if let s = activeShortcutIndex() ?? firstVisibleIndex() { showRing = true; openViewer(at: s, quick: false) }
        case 49:                                              // 空格：按住看大图，松开回来（照 Mac 的预览）
            guard !event.isARepeat, let s = activeShortcutIndex() ?? firstVisibleIndex() else { return }
            spaceDownAt = event.timestamp
            showRing = true
            openViewer(at: s, quick: true)
        default:
            switch event.charactersIgnoringModifiers?.lowercased() {
            case "0":
                if chromeMode == .embeddedShell { onOpenLaunchpad?() }
            case "/": openSearch()
            case "1": switchSource("mine")
            case "2": switchSource("pixiv")
            case "3": switchSource("pinterest")
            case "[": stepCat(-1)
            case "]": stepCat(1)
            case "s": if source == "mine", (cat["mine"] ?? "all") == "all" { triggerShuffle() }
            case "t": if source == "mine", cat["mine"] == "walls" { showWallThemes() }
            case "w": if let idx = activeShortcutIndex() { setAsWallpaper(idx) }
            case "d": if let idx = activeShortcutIndex() { download(idx, page: 0) }
            case "f": if let idx = activeShortcutIndex() { favorite(idx) }
            case "i", "m": if let idx = activeShortcutIndex() { popItemMenu(for: idx) }
            default: super.keyDown(with: event)
            }
        }
    }

    /// 大图那边松开空格时问：这次是不是「按住预览」
    func spaceReleased(at time: TimeInterval) -> Bool {
        defer { spaceQuick = false }
        return spaceQuick && time - spaceDownAt > 0.3
    }

    private func move(dx: Int, dy: Int) {
        guard !items.isEmpty else { return }
        let hadRing = showRing
        showRing = true
        // 还没有选框（或上次是鼠标点的）：先把框落在眼前那张上
        guard hadRing, let cur = selected, cur < masonry.frames.count else {
            let vis = scroll.documentVisibleRect
            let keep = selected.flatMap { $0 < masonry.frames.count && masonry.frames[$0].intersects(vis) ? $0 : nil }
            select(keep ?? firstVisibleIndex() ?? 0)
            return
        }
        let col = masonry.columnOf[cur], f = masonry.frames[cur]
        var best: Int?
        if dy != 0 {
            // 同一列里的上一张 / 下一张
            if dy > 0 { best = ((cur + 1)..<masonry.frames.count).first { masonry.columnOf[$0] == col } }
            else { best = (0..<cur).last { masonry.columnOf[$0] == col } }
        } else {
            // 隔壁那一列里高度上离得最近的一张
            let target = col + dx
            guard target >= 0, target < masonry.columns else { return }
            var bestD = CGFloat.greatestFiniteMagnitude
            for (i, c) in masonry.columnOf.enumerated() where c == target {
                let d = abs(masonry.frames[i].midY - f.midY)
                if d < bestD { bestD = d; best = i }
                else if masonry.frames[i].minY > f.maxY { break }
            }
        }
        if let best { select(best) }
        if let s = selected, s > items.count - masonry.columns * 3 { loadMore() }
    }

    // MARK: agent 实测

    /// HAKONIWA_TEST_GALLERY 里的一条指令（见 ShellWindowController.runGalleryTest）
    func testCommand(_ name: String, _ arg: String) -> String {
        #if DEBUG
        switch name {
        case "source": switchSource(arg)
        case "cat": switchCat(arg)
        case "theme": wallTheme = arg; rebuildBar(); reload()
        case "shuffle": triggerShuffle()
        case "cols": setColumns(Int(arg) ?? 4)
        case "scroll":
            scroll.contentView.scroll(to: NSPoint(x: 0, y: CGFloat(Double(arg) ?? 0)))
            scroll.reflectScrolledClipView(scroll.contentView)
        case "open": openViewer(at: Int(arg) ?? 0, quick: false)
        case "open-single":   // 点开第一张单图 / 第一件多图（连续阅读）
            if let i = items.firstIndex(where: { !prefs.readsAsStrip($0) }) { bring(i); openViewer(at: i, quick: false) } else { return "没有单图" }
        case "mode": prefs.readerMode = arg   // 只在这个窗口里临时换多图的看法，不写进箱庭的设置
        case "open-many":
            if let i = items.firstIndex(where: { $0.pageCount >= 4 }) { bring(i); openViewer(at: i, quick: false) } else { return "没有四页以上的" }
        case "open-multi":
            if let i = items.firstIndex(where: { prefs.readsAsStrip($0) }) { bring(i); openViewer(at: i, quick: false) } else { return "没有多图" }
        case "select": select(Int(arg) ?? 0)
        case "search": runSearch(arg)
        case "search-tag": searchTag(arg, source: source, exact: true)
        case "related": showRelated(of: Int(arg) ?? 0)
        case "author":
            if let idx = Int(arg), let it = viewerItem(idx), !it.authorID.isEmpty {
                openAuthor(id: it.authorID, name: it.author, avatar: it.authorAvatar, followed: it.authorFollowed)
            } else if !arg.isEmpty {
                openAuthor(id: arg, name: arg)
            } else {
                return "缺少画师参数"
            }
        case "author-mode": switchAuthorMode(arg)
        case "feed-back": popFeedSnapshot()
        case "feedstack": return "\(feedStack.count)"
        case "perform":   // perform:next / perform:open=123：照虹夏下指令的那条路走一遍
            let kv = arg.split(separator: "=", maxSplits: 1).map(String.init)
            let r = perform(kv[0], kv.count > 1 ? ["item_id": kv[1], "source": kv[1], "columns": Int(kv[1]) as Any] : [:])
            return r.ok ? "ok" : "没做成：\(r.reason)"
        case "wallpaper":
            guard let it = viewerItem(Int(arg) ?? 0), !it.isRemote else { return "不是我的图" }
            onWallpaper?(it.localSrc.hasPrefix("/static/") ? it.localSrc : it.full)
        case "trash": setTrashed(Int(arg) ?? 0, on: true)
        case "restore": setTrashed(Int(arg) ?? 0, on: false)
        case "trash-local":   // 按图的键删（放进「已删除」），找不到就不动
            guard let i = items.firstIndex(where: { $0.localKey == arg }) else { return "没找到 \(arg)" }
            setTrashed(i, on: true)
        case "itemkey": return viewerItem(Int(arg) ?? 0).map { "\($0.key) kind=\($0.mineKind) local=\($0.localKey) 已删=\(trashed.count)" } ?? "没有这张"
        case "download": download(Int(arg) ?? 0, page: 0)
        case "menu":   // 作品菜单里有哪些项
            return itemMenu(for: Int(arg) ?? 0, page: 0).items.map { $0.isSeparatorItem ? "—" : $0.title }.joined(separator: " | ")
        case "pref":   // pref:reader_mode=scroll 这类：改一项设置（会写进箱庭，测完要改回去）
            let kv = arg.split(separator: "=", maxSplits: 1).map(String.init)
            if kv.count == 2 { setPref([kv[0]: kv[1] == "true" ? true : (kv[1] == "false" ? false : (Int(kv[1]).map { $0 as Any } ?? kv[1]))], reload: false) }
        case "filter":
            let kv = arg.split(separator: "=", maxSplits: 1).map(String.init)
            if kv.count == 2 { searchOpts[kv[0]] = kv[1]; reload() }
        case "searchbox": openSearch()
        case "viewer": return viewer?.testCommand(arg) ?? "没开大图"
        case "state":
            return "source=\(source) cat=\(cat[source] ?? "") items=\(items.count) cols=\(masonry.columns) colW=\(masonry.columnWidth) "
                + "next=\(!next.isEmpty) status=\(status.stringValue) viewer=\(viewer?.testCommand("state") ?? "无") barHidden=\(barHidden) feedStack=\(feedStack.count)"
        default: return "不认识的指令 \(name)"
        }
        return "ok"
        #else
        return "debug-only"
        #endif
    }
}

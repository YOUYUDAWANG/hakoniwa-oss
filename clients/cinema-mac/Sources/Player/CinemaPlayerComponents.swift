import AppKit
import SDWebImage

// 放映厅原生播放器的光学玻璃组件与数据模型（2026-11-27 重构）：
// - 材质与看图一致：NSVisualEffectView(.hudWindow) + 暖黑微叠色 + 0.5pt 高光细边；
// - 强调色克制：全界面以纯白/灰白层级区分选中态，唯一的琥珀色只留给「跳过片头 / 下一集」关键时刻；
// - 追踪区只负责已显示控件的悬停反馈。

let cinemaAmber = NSColor(srgbRed: 0.91, green: 0.63, blue: 0.24, alpha: 1)
let cinemaWarmTint = NSColor(srgbRed: 0.08, green: 0.076, blue: 0.072, alpha: 0.56)

final class FlippedClipView: NSView {
    override var isFlipped: Bool { true }
}

final class ChromeContainerView: NSView {
    var interactive = true
    override func hitTest(_ point: NSPoint) -> NSView? {
        guard interactive, !isHidden, alphaValue > 0.05 else { return nil }
        let hit = super.hitTest(point)
        return hit === self ? nil : hit
    }
}

struct CinemaSubtitlePayload {
    var label: String
    var lang: String
    var ext: String
    var text: String
}

struct CinemaEpisodeItem {
    var id: String
    var season: Int?
    var episode: Int?
    var name: String
    var label: String
    var still: String
    var runtime: Int?
    var percent: Double
    var played: Bool
}

struct CinemaChapterItem {
    var name: String
    var start: Double
    var marker: String
}

struct CinemaVersionItem {
    var id: String
    var label: String
    var selected: Bool
}

struct CinemaRemoteSubItem {
    var id: String
    var name: String
    var provider: String
    var format: String
    var lang: String
    var matchNote: String = ""
}

struct CinemaSeriesPrefs {
    var dmSource: String = ""
    var dmOffset: Double = 0
    var dmOn: Bool?
    var audioLang: String = ""
    var subLang: String = ""
    var secSubLang: String = ""
    var anime4k: String = ""
    var epSubOffsets: [String: Double] = [:]
}

struct CinemaRequest {
    var sessionId: Int
    var id: String
    var seriesId: String
    var seriesName: String
    var sourceId: String
    var url: String
    var backdrop: String
    var title: String
    var start: Double
    var hasPrev: Bool
    var hasNext: Bool
    var nextLabel: String
    var subtitles: [CinemaSubtitlePayload]
    var episodes: [CinemaEpisodeItem]
    var chapters: [CinemaChapterItem]
    var versions: [CinemaVersionItem]
    var intro: CinemaIntroRange?
    var seriesPrefs: CinemaSeriesPrefs
    var videoCut: String = ""
    var videoCutLabel: String = ""
    var originalLanguage: String = ""
    var httpHeaderFields: String? = nil
}

func cinemaFmtTime(_ s: Double) -> String {
    let t = max(0, Int(s.rounded(.down)))
    let h = t / 3600, m = (t % 3600) / 60, r = t % 60
    return h > 0 ? String(format: "%d:%02d:%02d", h, m, r) : String(format: "%d:%02d", m, r)
}

/// 真毛玻璃容器（与看图 GlassCapsule 同源：系统 HUD 毛玻璃 + 暖黑叠色 + 细微内高光边）。
class CinemaGlassBox: NSView {
    private let fx = NSVisualEffectView()
    private let tintView = NSView()
    var cornerRadius: CGFloat? { didSet { needsLayout = true } }

    init(radius: CGFloat? = nil, tintAlpha: CGFloat = 0.56) {
        self.cornerRadius = radius
        super.init(frame: .zero)
        wantsLayer = true
        layer?.masksToBounds = true
        layer?.cornerCurve = .continuous
        layer?.borderWidth = 0.5
        layer?.borderColor = NSColor.white.withAlphaComponent(0.13).cgColor

        fx.material = .hudWindow
        fx.blendingMode = .withinWindow
        fx.state = .active
        fx.appearance = NSAppearance(named: .darkAqua)
        fx.autoresizingMask = [.width, .height]
        addSubview(fx)

        tintView.wantsLayer = true
        tintView.layer?.backgroundColor = NSColor(srgbRed: 0.08, green: 0.076, blue: 0.072, alpha: tintAlpha).cgColor
        tintView.autoresizingMask = [.width, .height]
        addSubview(tintView)
        translatesAutoresizingMaskIntoConstraints = false
    }
    required init?(coder: NSCoder) { fatalError() }

    override func layout() {
        super.layout()
        fx.frame = bounds
        tintView.frame = bounds
        layer?.cornerRadius = cornerRadius ?? (bounds.height / 2)
    }

    override func mouseDown(with event: NSEvent) {}
}

/// 纯净无底片几何圆图标按钮（纯 NSView 承载，彻底规避 macOS 27 NSButtonCell 纵向边距膨胀；不抢键盘焦点）。
final class IconButton: NSView {
    var onPress: (() -> Void)?
    private let hitSize: CGFloat
    private let symbolPt: CGFloat
    private let iconView = NSImageView()
    private var hovering = false { didSet { refreshAppearance() } }
    private var activeState = false { didSet { refreshAppearance() } }
    private var currentSymbol: String

    override var acceptsFirstResponder: Bool { false }

    init(symbol: String, tip: String, size: CGFloat = 36, symbolPt: CGFloat = 15.5) {
        self.hitSize = size
        self.symbolPt = symbolPt
        self.currentSymbol = symbol
        super.init(frame: NSRect(x: 0, y: 0, width: size, height: size))
        wantsLayer = true
        layer?.cornerRadius = size / 2
        layer?.cornerCurve = .continuous
        toolTip = tip
        setAccessibilityElement(true)
        setAccessibilityRole(.button)
        setAccessibilityLabel(tip)
        iconView.imageScaling = .scaleNone
        iconView.translatesAutoresizingMaskIntoConstraints = false
        addSubview(iconView)
        translatesAutoresizingMaskIntoConstraints = false
        NSLayoutConstraint.activate([
            widthAnchor.constraint(equalToConstant: size),
            heightAnchor.constraint(equalToConstant: size),
            iconView.centerXAnchor.constraint(equalTo: centerXAnchor),
            iconView.centerYAnchor.constraint(equalTo: centerYAnchor),
        ])
        setSymbol(symbol)
        refreshAppearance()
    }
    required init?(coder: NSCoder) { fatalError() }

    func setSymbol(_ name: String) {
        currentSymbol = name
        let cfg = NSImage.SymbolConfiguration(pointSize: symbolPt, weight: .semibold)
        iconView.image = NSImage(systemSymbolName: name, accessibilityDescription: toolTip)?.withSymbolConfiguration(cfg)
        refreshAppearance()
    }

    func setActive(_ on: Bool) {
        activeState = on
    }

    private func refreshAppearance() {
        if activeState {
            layer?.backgroundColor = NSColor.white.withAlphaComponent(hovering ? 0.26 : 0.18).cgColor
            iconView.contentTintColor = .white
        } else {
            layer?.backgroundColor = NSColor.white.withAlphaComponent(hovering ? 0.12 : 0).cgColor
            iconView.contentTintColor = NSColor.white.withAlphaComponent(hovering ? 1.0 : 0.86)
        }
    }

    override func updateTrackingAreas() {
        super.updateTrackingAreas()
        trackingAreas.forEach(removeTrackingArea)
        addTrackingArea(NSTrackingArea(rect: bounds, options: [.mouseEnteredAndExited, .activeAlways], owner: self))
    }
    override func mouseEntered(with e: NSEvent) { hovering = true }
    override func mouseExited(with e: NSEvent) { hovering = false }
    override func mouseDown(with e: NSEvent) { onPress?() }
    override func accessibilityPerformPress() -> Bool { onPress?(); return true }
}

/// 精巧胶囊按钮：普通选中态用纯白亮底深墨字，只有 accent=true（跳过片头/立即播放）才用琥珀色。
final class PillButton: NSButton {
    var onPress: (() -> Void)?
    private var hovering = false { didSet { refreshStyle() } }
    private var isSelected = false { didSet { refreshStyle() } }
    private let isAmberAccent: Bool

    override var acceptsFirstResponder: Bool { false }

    init(title: String, symbol: String? = nil, tip: String = "", accent: Bool = false, height: CGFloat = 28) {
        self.isAmberAccent = accent
        super.init(frame: .zero)
        refusesFirstResponder = true
        isBordered = false
        wantsLayer = true
        layer?.cornerRadius = height / 2
        layer?.cornerCurve = .continuous
        toolTip = tip.isEmpty ? nil : tip
        setAccessibilityLabel(tip.isEmpty ? title : tip)
        target = self
        action = #selector(pressed)
        translatesAutoresizingMaskIntoConstraints = false
        heightAnchor.constraint(equalToConstant: height).isActive = true
        setLabel(title, symbol: symbol)
    }
    required init?(coder: NSCoder) { fatalError() }

    private var currentTitle = ""
    private var currentSymbol: String?

    func setLabel(_ text: String, symbol: String? = nil) {
        currentTitle = text
        currentSymbol = symbol
        refreshStyle()
    }

    func setActive(_ on: Bool) {
        isSelected = on
    }

    private func refreshStyle() {
        let fg: NSColor
        if isAmberAccent {
            layer?.backgroundColor = (hovering ? cinemaAmber.blended(withFraction: 0.12, of: .white) ?? cinemaAmber : cinemaAmber).cgColor
            fg = NSColor(srgbRed: 0.09, green: 0.08, blue: 0.07, alpha: 1)
        } else if isSelected {
            layer?.backgroundColor = NSColor.white.withAlphaComponent(hovering ? 0.96 : 0.88).cgColor
            fg = NSColor(white: 0.08, alpha: 1)
        } else {
            layer?.backgroundColor = NSColor.white.withAlphaComponent(hovering ? 0.18 : 0.09).cgColor
            fg = NSColor.white.withAlphaComponent(hovering ? 0.98 : 0.82)
        }
        contentTintColor = fg
        let font = NSFont.monospacedDigitSystemFont(ofSize: 12, weight: (isSelected || isAmberAccent) ? .semibold : .medium)
        let style = NSMutableParagraphStyle()
        style.alignment = .center
        style.lineBreakMode = .byTruncatingMiddle
        attributedTitle = NSAttributedString(string: currentTitle, attributes: [
            .font: font,
            .foregroundColor: fg,
            .paragraphStyle: style,
        ])
        if (toolTip ?? "").isEmpty && currentTitle.count > 16 {
            toolTip = currentTitle
        }
        if let sym = currentSymbol {
            let cfg = NSImage.SymbolConfiguration(pointSize: 11.5, weight: .semibold)
            image = NSImage(systemSymbolName: sym, accessibilityDescription: currentTitle)?.withSymbolConfiguration(cfg)
            imagePosition = .imageLeading
        } else {
            image = nil
            imagePosition = .noImage
        }
    }

    override var intrinsicContentSize: NSSize {
        let s = super.intrinsicContentSize
        return NSSize(width: s.width + (currentSymbol != nil ? 22 : 20), height: s.height)
    }

    override func updateTrackingAreas() {
        super.updateTrackingAreas()
        trackingAreas.forEach(removeTrackingArea)
        addTrackingArea(NSTrackingArea(rect: bounds, options: [.mouseEnteredAndExited, .activeAlways], owner: self))
    }
    override func mouseEntered(with e: NSEvent) { hovering = true }
    override func mouseExited(with e: NSEvent) { hovering = false }
    @objc private func pressed() { onPress?() }
}


/// 画面中央轻盈图标脉冲反馈（暂停/继续、快进/快退时 0.10s 浮现、0.40s 淡出，取代廉价的顶部文字刷屏）。
final class CinemaCenterPulse: CinemaGlassBox {
    private let iconView = NSImageView()
    private let subLabel = NSTextField(labelWithString: "")
    private var hideTimer: Timer?

    override var acceptsFirstResponder: Bool { false }
    override func hitTest(_ point: NSPoint) -> NSView? { nil }

    init() {
        super.init(radius: 42, tintAlpha: 0.48)
        alphaValue = 0
        isHidden = true

        iconView.contentTintColor = .white
        iconView.translatesAutoresizingMaskIntoConstraints = false
        subLabel.font = .monospacedDigitSystemFont(ofSize: 12, weight: .semibold)
        subLabel.textColor = NSColor.white.withAlphaComponent(0.9)
        subLabel.alignment = .center
        subLabel.isHidden = true

        let col = NSStackView(views: [iconView, subLabel])
        col.orientation = .vertical
        col.alignment = .centerX
        col.spacing = 4
        col.translatesAutoresizingMaskIntoConstraints = false
        addSubview(col)

        NSLayoutConstraint.activate([
            widthAnchor.constraint(equalToConstant: 84),
            heightAnchor.constraint(equalToConstant: 84),
            col.centerXAnchor.constraint(equalTo: centerXAnchor),
            col.centerYAnchor.constraint(equalTo: centerYAnchor),
        ])
    }
    required init?(coder: NSCoder) { fatalError() }

    func pulse(symbol: String, caption: String? = nil) {
        hideTimer?.invalidate()
        let cfg = NSImage.SymbolConfiguration(pointSize: caption == nil ? 28 : 23, weight: .semibold)
        iconView.image = NSImage(systemSymbolName: symbol, accessibilityDescription: nil)?.withSymbolConfiguration(cfg)
        if let caption, !caption.isEmpty {
            subLabel.stringValue = caption
            subLabel.isHidden = false
        } else {
            subLabel.isHidden = true
        }
        isHidden = false
        let reduce = NSWorkspace.shared.accessibilityDisplayShouldReduceMotion
        NSAnimationContext.runAnimationGroup { ctx in
            ctx.duration = reduce ? 0 : 0.10
            animator().alphaValue = 1
        }
        hideTimer = Timer.scheduledTimer(withTimeInterval: 0.44, repeats: false) { [weak self] _ in
            guard let self else { return }
            NSAnimationContext.runAnimationGroup({ ctx in
                ctx.duration = reduce ? 0 : 0.22
                self.animator().alphaValue = 0
            }, completionHandler: { [weak self] in
                if self?.alphaValue == 0 { self?.isHidden = true }
            })
        }
    }
}

/// 光学进度条：平时 4pt 细白轨、悬停变 7pt；Apple TV 式 2px 缝隙章节分段 + 切口微亮吸附；弹幕高能曲线；片头微光标记；真玻璃悬停气泡。
final class SeekBar: NSView {
    var fraction: Double = 0 { didSet { if !dragging { needsDisplay = true } } }
    var buffered: Double = 0 { didSet { needsDisplay = true } }
    var duration: Double = 0 { didSet { needsDisplay = true } }
    var chapters: [(title: String, time: Double)] = [] { didSet { needsDisplay = true } }
    var introRange: (start: Double, end: Double)? { didSet { needsDisplay = true } }
    var abLoopRange: (a: Double, b: Double?)? { didSet { needsDisplay = true } }
    var danmakuDensity: [CGFloat] = [] { didSet { needsDisplay = true } }
    var onPreview: ((Double?) -> Void)?
    var onSeekHint: ((Double?) -> Void)?
    var onThumbnailRequest: ((Double?) -> Void)?
    var onSeek: ((Double) -> Void)?
    var onChapterSnap: ((Int) -> Void)?

    var isDragging: Bool { dragging }

    private var hovering = false
    private var hoverX: CGFloat = 0
    private var hoveredChapterIndex: Int?
    private var dragging = false
    private var dragFraction: Double = 0
    private let tipBox = CinemaGlassBox(radius: 12, tintAlpha: 0.78)
    private let tipThumb = CinemaBackdropImageView()
    private let tipLabel = NSTextField(labelWithString: "")
    private var tipThumbWidthConstraint: NSLayoutConstraint?
    private var tipThumbHeightConstraint: NSLayoutConstraint?
    private var currentThumbBucket: Int?

    private weak var tipHostView: NSView?

    override var acceptsFirstResponder: Bool { false }

    override init(frame: NSRect) {
        super.init(frame: frame)
        wantsLayer = true
        layer?.masksToBounds = false

        tipThumb.imageScaling = .scaleProportionallyUpOrDown
        tipThumb.wantsLayer = true
        tipThumb.layer?.cornerRadius = 7
        tipThumb.layer?.cornerCurve = .continuous
        tipThumb.layer?.masksToBounds = true
        tipThumb.layer?.backgroundColor = NSColor.black.cgColor
        tipThumb.translatesAutoresizingMaskIntoConstraints = false
        tipThumb.isHidden = true

        tipLabel.font = .monospacedDigitSystemFont(ofSize: 11.5, weight: .semibold)
        tipLabel.textColor = .white
        tipLabel.alignment = .center
        tipLabel.lineBreakMode = .byTruncatingTail
        tipLabel.translatesAutoresizingMaskIntoConstraints = false

        let tipStack = NSStackView(views: [tipThumb, tipLabel])
        tipStack.orientation = .vertical
        tipStack.alignment = .centerX
        tipStack.spacing = 6
        tipStack.translatesAutoresizingMaskIntoConstraints = false
        tipBox.addSubview(tipStack)
        tipBox.isHidden = true
        addSubview(tipBox)

        let tw = tipThumb.widthAnchor.constraint(equalToConstant: 208)
        let th = tipThumb.heightAnchor.constraint(equalToConstant: 117)
        tipThumbWidthConstraint = tw
        tipThumbHeightConstraint = th
        NSLayoutConstraint.activate([
            tw, th,
            tipStack.leadingAnchor.constraint(equalTo: tipBox.leadingAnchor, constant: 8),
            tipStack.trailingAnchor.constraint(equalTo: tipBox.trailingAnchor, constant: -8),
            tipStack.topAnchor.constraint(equalTo: tipBox.topAnchor, constant: 6),
            tipStack.bottomAnchor.constraint(equalTo: tipBox.bottomAnchor, constant: -6),
            tipBox.widthAnchor.constraint(lessThanOrEqualToConstant: 260),
        ])
    }
    required init?(coder: NSCoder) { fatalError() }

    func setPreviewThumbnail(_ image: NSImage?, forBucket bucket: Int) {
        guard hovering || dragging, currentThumbBucket == bucket else { return }
        if let image {
            let ratio = image.size.height > 0 ? image.size.width / image.size.height : (16.0 / 9.0)
            let w: CGFloat = 208
            let h = max(84, min(140, round(w / max(0.8, ratio))))
            tipThumbWidthConstraint?.constant = w
            tipThumbHeightConstraint?.constant = h
            tipThumb.image = image
            tipThumb.isHidden = false
        } else {
            tipThumb.image = nil
            tipThumb.isHidden = true
        }
        repositionTipBox(atX: hoverX)
    }

    func clearPreviewThumbnail() {
        currentThumbBucket = nil
        tipThumb.image = nil
        tipThumb.isHidden = true
    }

    /// 将悬停时间/章节气泡挂到外层非裁切宿主（如 chrome），避免被 bottomDock 的圆角 masksToBounds 切掉。
    func attachTip(to host: NSView) {
        tipHostView = host
        tipBox.removeFromSuperview()
        tipBox.translatesAutoresizingMaskIntoConstraints = true
        host.addSubview(tipBox)
    }

    func hideTip() {
        hovering = false
        hoveredChapterIndex = nil
        tipBox.isHidden = true
        onThumbnailRequest?(nil)
        needsDisplay = true
    }

    override func updateTrackingAreas() {
        super.updateTrackingAreas()
        trackingAreas.forEach(removeTrackingArea)
        addTrackingArea(NSTrackingArea(rect: bounds, options: [.mouseEnteredAndExited, .mouseMoved, .activeAlways], owner: self))
    }

    override func mouseEntered(with e: NSEvent) { hovering = true; updateHover(e) }
    override func mouseMoved(with e: NSEvent) { updateHover(e) }
    override func mouseExited(with e: NSEvent) {
        hovering = false
        hoveredChapterIndex = nil
        onSeekHint?(nil)
        onThumbnailRequest?(nil)
        if !dragging {
            tipBox.isHidden = true
            onPreview?(nil)
        }
        needsDisplay = true
    }

    override func mouseDown(with e: NSEvent) {
        dragging = true
        dragFraction = frac(for: e)
        updateHover(e)
        onPreview?(dragFraction)
        needsDisplay = true
    }
    override func mouseDragged(with e: NSEvent) {
        guard dragging else { return }
        dragFraction = frac(for: e)
        updateHover(e)
        onPreview?(dragFraction)
        needsDisplay = true
    }
    override func mouseUp(with e: NSEvent) {
        guard dragging else { return }
        dragging = false
        onSeekHint?(nil)
        let x = max(0, min(bounds.width, convert(e.locationInWindow, from: nil).x))
        if let snapIdx = nearestChapterNotch(atX: x), duration > 0 {
            let chTime = chapters[snapIdx].time
            fraction = max(0, min(1, chTime / duration))
            onPreview?(nil)
            if let onChapterSnap {
                onChapterSnap(snapIdx)
            } else {
                onSeek?(fraction)
            }
        } else {
            let f = frac(for: e)
            fraction = f
            onPreview?(nil)
            onSeek?(f)
        }
        if !hovering { tipBox.isHidden = true }
        needsDisplay = true
    }

    private func frac(for e: NSEvent) -> Double {
        let x = convert(e.locationInWindow, from: nil).x
        return max(0, min(1, Double(x / max(bounds.width, 1))))
    }

    private func nearestChapterNotch(atX x: CGFloat) -> Int? {
        guard duration > 0, chapters.count > 1, bounds.width > 10 else { return nil }
        var bestIdx: Int?
        var bestDist: CGFloat = 7.0
        for (idx, ch) in chapters.enumerated() where ch.time > 2 && ch.time < duration - 2 {
            let cx = bounds.width * CGFloat(ch.time / duration)
            let d = abs(cx - x)
            if d < bestDist {
                bestDist = d
                bestIdx = idx
            }
        }
        return bestIdx
    }

    private func chapterName(at time: Double) -> String {
        guard !chapters.isEmpty else { return "" }
        var cur = ""
        for ch in chapters where ch.time <= time + 0.5 { cur = ch.title }
        return cur
    }

    private func updateHover(_ e: NSEvent) {
        let x = max(0, min(bounds.width, convert(e.locationInWindow, from: nil).x))
        hoverX = x
        hoveredChapterIndex = nearestChapterNotch(atX: x)
        let f = Double(x / max(bounds.width, 1))
        if duration > 0 {
            let targetSec = hoveredChapterIndex.map { chapters[$0].time } ?? (f * duration)
            onSeekHint?(targetSec)
            let bucket = CinemaThumbnailer.bucketKey(for: targetSec)
            if currentThumbBucket != bucket {
                currentThumbBucket = bucket
                onThumbnailRequest?(targetSec)
            }
            if let snapIdx = hoveredChapterIndex {
                let ch = chapters[snapIdx]
                tipLabel.stringValue = "\(cinemaFmtTime(ch.time)) · 章节：\(ch.title)"
            } else {
                let t = f * duration
                let ch = chapterName(at: t)
                tipLabel.stringValue = ch.isEmpty ? cinemaFmtTime(t) : "\(cinemaFmtTime(t)) · \(ch)"
            }
            repositionTipBox(atX: x)
            tipBox.isHidden = false
        } else {
            tipBox.isHidden = true
        }
        needsDisplay = true
    }

    private func repositionTipBox(atX x: CGFloat) {
        tipBox.layoutSubtreeIfNeeded()
        let sz = tipBox.fittingSize
        if let host = tipHostView {
            let anchor = host.convert(NSPoint(x: x, y: bounds.height), from: self)
            let minX: CGFloat = 16
            let maxX = max(minX, host.bounds.width - sz.width - 16)
            let tx = max(minX, min(maxX, anchor.x - sz.width / 2))
            let ty = min(host.bounds.height - sz.height - 8, anchor.y + 16)
            tipBox.frame = NSRect(x: tx, y: ty, width: sz.width, height: sz.height)
        } else {
            let tx = max(0, min(bounds.width - sz.width, x - sz.width / 2))
            tipBox.frame = NSRect(x: tx, y: bounds.height + 6, width: sz.width, height: sz.height)
        }
    }

    override func draw(_ dirty: NSRect) {
        let active = hovering || dragging
        let h: CGFloat = active ? 6.5 : 4.0
        let y: CGFloat = danmakuDensity.count >= 4 ? max(3.0, (bounds.height - h) * 0.28) : (bounds.height - h) / 2
        let shown = dragging ? dragFraction : fraction
        let w = bounds.width
        guard w > 4 else { return }

        // 弹幕高能密度曲线（克制纯白极淡渐变波峰，贴合进度轨上方，严格限在 bounds 内不被裁顶）
        if danmakuDensity.count >= 4, let ctx = NSGraphicsContext.current?.cgContext {
            let baseY = y + h + 1.0
            let availH = max(0, bounds.height - baseY - 0.5)
            let maxPeakH: CGFloat = min(active ? 11.5 : 8.5, availH)
            if maxPeakH >= 2.0 {
                let step = w / CGFloat(danmakuDensity.count - 1)
                let pts: [CGPoint] = danmakuDensity.enumerated().map { idx, val in
                    CGPoint(x: CGFloat(idx) * step, y: baseY + val * maxPeakH)
                }
                let curve = CGMutablePath()
                curve.move(to: CGPoint(x: 0, y: baseY))
                curve.addLine(to: pts[0])
                for i in 1..<pts.count {
                    let prev = pts[i - 1]
                    let cur = pts[i]
                    let midX = (prev.x + cur.x) * 0.5
                    curve.addCurve(
                        to: cur,
                        control1: CGPoint(x: midX, y: prev.y),
                        control2: CGPoint(x: midX, y: cur.y)
                    )
                }
                curve.addLine(to: CGPoint(x: w, y: baseY))
                curve.closeSubpath()

                ctx.saveGState()
                ctx.addPath(curve)
                ctx.clip()
                let topAlpha: CGFloat = active ? 0.24 : 0.14
                let colors = [
                    NSColor.white.withAlphaComponent(topAlpha).cgColor,
                    NSColor.white.withAlphaComponent(0.0).cgColor,
                ] as CFArray
                if let grad = CGGradient(colorsSpace: CGColorSpaceCreateDeviceRGB(), colors: colors, locations: [0, 1]) {
                    ctx.drawLinearGradient(
                        grad,
                        start: CGPoint(x: 0, y: baseY + maxPeakH),
                        end: CGPoint(x: 0, y: baseY),
                        options: []
                    )
                }
                ctx.restoreGState()
            }
        }

        // 底轨 + 缓冲 + 悬停预览 + 纯白已播轨
        NSColor.white.withAlphaComponent(0.20).setFill()
        NSBezierPath(roundedRect: NSRect(x: 0, y: y, width: w, height: h), xRadius: h / 2, yRadius: h / 2).fill()

        if buffered > 0 {
            NSColor.white.withAlphaComponent(0.34).setFill()
            NSBezierPath(roundedRect: NSRect(x: 0, y: y, width: w * buffered, height: h), xRadius: h / 2, yRadius: h / 2).fill()
        }
        if let intro = introRange, duration > 0, intro.end > intro.start {
            let ix = w * CGFloat(max(0, intro.start / duration))
            let iw = w * CGFloat(min(1, intro.end / duration)) - ix
            if iw > 2 {
                cinemaAmber.withAlphaComponent(0.45).setFill()
                NSRect(x: ix, y: y, width: iw, height: h).fill()
            }
        }
        if let ab = abLoopRange, duration > 0 {
            let ax = w * CGFloat(max(0, min(1, ab.a / duration)))
            if let b = ab.b, b > ab.a {
                let bx = w * CGFloat(max(0, min(1, b / duration)))
                cinemaAmber.withAlphaComponent(0.72).setFill()
                NSBezierPath(roundedRect: NSRect(x: ax, y: y - 1, width: max(3, bx - ax), height: h + 2), xRadius: (h + 2) / 2, yRadius: (h + 2) / 2).fill()
                NSColor.white.setFill()
                NSBezierPath(roundedRect: NSRect(x: bx - 1.5, y: y - 3, width: 3, height: h + 6), xRadius: 1.5, yRadius: 1.5).fill()
            }
            cinemaAmber.setFill()
            NSBezierPath(roundedRect: NSRect(x: ax - 1.5, y: y - 3, width: 3, height: h + 6), xRadius: 1.5, yRadius: 1.5).fill()
        }
        if active && !dragging {
            NSColor.white.withAlphaComponent(0.16).setFill()
            NSBezierPath(roundedRect: NSRect(x: 0, y: y, width: hoverX, height: h), xRadius: h / 2, yRadius: h / 2).fill()
        }
        cinemaAmber.setFill()
        NSBezierPath(roundedRect: NSRect(x: 0, y: y, width: w * shown, height: h), xRadius: h / 2, yRadius: h / 2).fill()

        // Apple TV 式 2px 章节切口 + 悬停切口微亮吸附提示
        if duration > 0, chapters.count > 1, let ctx = NSGraphicsContext.current?.cgContext {
            ctx.saveGState()
            ctx.setBlendMode(.destinationOut)
            ctx.setFillColor(NSColor.black.cgColor)
            for ch in chapters where ch.time > 2 && ch.time < duration - 2 {
                let cx = w * CGFloat(ch.time / duration)
                ctx.fill(CGRect(x: cx - 1, y: y - 0.5, width: 2, height: h + 1))
            }
            ctx.restoreGState()

            if let snapIdx = hoveredChapterIndex, snapIdx < chapters.count {
                let cx = w * CGFloat(chapters[snapIdx].time / duration)
                NSColor.white.withAlphaComponent(0.95).setFill()
                NSBezierPath(roundedRect: NSRect(x: cx - 1.5, y: y - 2.5, width: 3, height: h + 5), xRadius: 1.5, yRadius: 1.5).fill()
            }
        }

        if active {
            let r: CGFloat = 6.5
            NSColor.white.setFill()
            NSBezierPath(ovalIn: NSRect(x: max(0, min(w - r * 2, w * shown - r)), y: y + h / 2 - r, width: r * 2, height: r * 2)).fill()
        }
    }
}

/// 精巧内联音量条（0–130%，不抢焦点，.activeAlways）。
final class VolumeBar: NSView {
    var fraction: Double = 1.0 / 1.3 { didSet { needsDisplay = true } }
    var onChange: ((Double) -> Void)?
    private var hovering = false { didSet { needsDisplay = true } }

    override var acceptsFirstResponder: Bool { false }

    init() {
        super.init(frame: .zero)
        translatesAutoresizingMaskIntoConstraints = false
        NSLayoutConstraint.activate([
            widthAnchor.constraint(equalToConstant: 64),
            heightAnchor.constraint(equalToConstant: 24),
        ])
    }
    required init?(coder: NSCoder) { fatalError() }

    override func updateTrackingAreas() {
        super.updateTrackingAreas()
        trackingAreas.forEach(removeTrackingArea)
        addTrackingArea(NSTrackingArea(rect: bounds, options: [.mouseEnteredAndExited, .activeAlways], owner: self))
    }
    override func mouseEntered(with e: NSEvent) { hovering = true }
    override func mouseExited(with e: NSEvent) { hovering = false }
    override func mouseDown(with e: NSEvent) { update(e) }
    override func mouseDragged(with e: NSEvent) { update(e) }
    private func update(_ e: NSEvent) {
        let f = max(0, min(1, Double(convert(e.locationInWindow, from: nil).x / max(bounds.width, 1))))
        fraction = f
        onChange?(f)
    }

    override func draw(_ dirty: NSRect) {
        let h: CGFloat = hovering ? 4.5 : 3.0
        let y = (bounds.height - h) / 2
        NSColor.white.withAlphaComponent(0.22).setFill()
        NSBezierPath(roundedRect: NSRect(x: 0, y: y, width: bounds.width, height: h), xRadius: h / 2, yRadius: h / 2).fill()
        NSColor.white.withAlphaComponent(0.92).setFill()
        NSBezierPath(roundedRect: NSRect(x: 0, y: y, width: bounds.width * fraction, height: h), xRadius: h / 2, yRadius: h / 2).fill()
        if hovering {
            let r: CGFloat = 5
            NSBezierPath(ovalIn: NSRect(x: max(0, min(bounds.width - r * 2, bounds.width * fraction - r)), y: bounds.midY - r, width: r * 2, height: r * 2)).fill()
        }
    }
}

/// 顶中轻胶囊提示（仅用于轨道切换、超分档位、弹幕加载结果等状态说明）。
final class CinemaHUD: CinemaGlassBox {
    private let iconView = NSImageView()
    private let label = NSTextField(labelWithString: "")
    private var timer: Timer?

    override var acceptsFirstResponder: Bool { false }
    override func hitTest(_ point: NSPoint) -> NSView? { nil }

    init() {
        super.init(radius: 18, tintAlpha: 0.62)
        alphaValue = 0
        isHidden = true

        iconView.contentTintColor = .white
        iconView.translatesAutoresizingMaskIntoConstraints = false
        label.font = .monospacedDigitSystemFont(ofSize: 13, weight: .medium)
        label.textColor = .white
        label.lineBreakMode = .byTruncatingTail

        let stack = NSStackView(views: [iconView, label])
        stack.spacing = 7
        stack.alignment = .centerY
        stack.translatesAutoresizingMaskIntoConstraints = false
        addSubview(stack)
        NSLayoutConstraint.activate([
            stack.leadingAnchor.constraint(equalTo: leadingAnchor, constant: 14),
            stack.trailingAnchor.constraint(equalTo: trailingAnchor, constant: -14),
            stack.topAnchor.constraint(equalTo: topAnchor, constant: 7),
            stack.bottomAnchor.constraint(equalTo: bottomAnchor, constant: -7),
            widthAnchor.constraint(lessThanOrEqualToConstant: 460),
        ])
    }
    required init?(coder: NSCoder) { fatalError() }

    func show(_ text: String, symbol: String? = nil, seconds: Double = 1.6) {
        timer?.invalidate()
        label.stringValue = text
        if let symbol {
            let cfg = NSImage.SymbolConfiguration(pointSize: 12.5, weight: .semibold)
            iconView.image = NSImage(systemSymbolName: symbol, accessibilityDescription: nil)?.withSymbolConfiguration(cfg)
            iconView.isHidden = false
        } else {
            iconView.isHidden = true
        }
        isHidden = false
        let dur = NSWorkspace.shared.accessibilityDisplayShouldReduceMotion ? 0 : 0.12
        NSAnimationContext.runAnimationGroup { $0.duration = dur; animator().alphaValue = 1 }
        if seconds > 0 {
            timer = Timer.scheduledTimer(withTimeInterval: seconds, repeats: false) { [weak self] _ in self?.hide() }
        }
    }

    func hide() {
        timer?.invalidate()
        guard !isHidden else { return }
        let dur = NSWorkspace.shared.accessibilityDisplayShouldReduceMotion ? 0 : 0.16
        NSAnimationContext.runAnimationGroup({ $0.duration = dur; animator().alphaValue = 0 }, completionHandler: { [weak self] in
            if self?.alphaValue == 0 { self?.isHidden = true }
        })
    }
}

/// 片尾下一集悬浮卡（真毛玻璃基底 + 下集剧照缩略图 + 支持片尾 ED 轻柔跳过模式；暂停时自动冻结倒计时）。
final class CinemaNextUpCard: CinemaGlassBox {
    var onPlayNow: (() -> Void)?
    var onCancel: (() -> Void)?
    private let thumbView = CinemaBackdropImageView()
    private let titleLabel = NSTextField(labelWithString: "")
    private let countLabel = NSTextField(labelWithString: "")
    private let nowBtn = PillButton(title: "下一集", symbol: "play.fill", tip: "立刻播放下一集", accent: true)
    private var timer: Timer?
    private var remain = 8
    private var frozen = false
    private var gentleEdMode = false

    override var acceptsFirstResponder: Bool { false }

    init() {
        super.init(radius: 16, tintAlpha: 0.72)
        isHidden = true

        thumbView.imageScaling = .scaleProportionallyUpOrDown
        thumbView.wantsLayer = true
        thumbView.layer?.cornerRadius = 8
        thumbView.layer?.cornerCurve = .continuous
        thumbView.layer?.masksToBounds = true
        thumbView.layer?.backgroundColor = NSColor.white.withAlphaComponent(0.08).cgColor
        thumbView.translatesAutoresizingMaskIntoConstraints = false
        thumbView.isHidden = true

        titleLabel.font = .systemFont(ofSize: 13.5, weight: .semibold)
        titleLabel.textColor = .white
        titleLabel.lineBreakMode = .byTruncatingTail
        countLabel.font = .monospacedDigitSystemFont(ofSize: 11.5, weight: .medium)
        countLabel.textColor = NSColor.white.withAlphaComponent(0.70)

        nowBtn.onPress = { [weak self] in self?.cancel(); self?.onPlayNow?() }
        let cancelBtn = PillButton(title: "留在当前", tip: "关闭下一集提示")
        cancelBtn.onPress = { [weak self] in self?.cancel(); self?.onCancel?() }

        let btns = NSStackView(views: [nowBtn, cancelBtn])
        btns.spacing = 8
        let col = NSStackView(views: [countLabel, titleLabel, btns])
        col.orientation = .vertical
        col.alignment = .leading
        col.spacing = 6

        let row = NSStackView(views: [thumbView, col])
        row.alignment = .centerY
        row.spacing = 12
        row.translatesAutoresizingMaskIntoConstraints = false
        addSubview(row)
        NSLayoutConstraint.activate([
            thumbView.widthAnchor.constraint(equalToConstant: 116),
            thumbView.heightAnchor.constraint(equalToConstant: 66),
            row.leadingAnchor.constraint(equalTo: leadingAnchor, constant: 14),
            row.trailingAnchor.constraint(equalTo: trailingAnchor, constant: -14),
            row.topAnchor.constraint(equalTo: topAnchor, constant: 12),
            row.bottomAnchor.constraint(equalTo: bottomAnchor, constant: -12),
            widthAnchor.constraint(lessThanOrEqualToConstant: 420),
        ])
    }
    required init?(coder: NSCoder) { fatalError() }

    private func loadStill(_ raw: String?) {
        if let raw, !raw.isEmpty, let url = CinemaImageBridge.shared.url(raw) {
            thumbView.isHidden = false
            thumbView.sd_setImage(with: url, placeholderImage: nil, options: [.retryFailed, .scaleDownLargeImages])
        } else {
            thumbView.sd_cancelCurrentImageLoad()
            thumbView.image = nil
            thumbView.isHidden = true
        }
    }

    func setPaused(_ paused: Bool) {
        frozen = paused
        if !isHidden && !gentleEdMode {
            countLabel.stringValue = paused ? "已暂停自动连播" : "\(remain) 秒后播放下一集"
        }
    }

    /// 片尾 ED 响起时立即展示「跳过片尾 · 下一集」，不强行倒计时切走，方便听 ED 或随时一点切集。
    func showGentleEDSkip(nextLabel: String, stillURL: String? = nil) {
        timer?.invalidate()
        timer = nil
        gentleEdMode = true
        nowBtn.setLabel("跳过片尾", symbol: "forward.end.fill")
        titleLabel.stringValue = nextLabel.isEmpty ? "下一集" : nextLabel
        countLabel.stringValue = "片尾曲进行中 · 点击立刻连播"
        loadStill(stillURL)
        isHidden = false
    }

    func start(nextLabel: String, stillURL: String? = nil, seconds: Int = 8, paused: Bool = false) {
        timer?.invalidate()
        gentleEdMode = false
        remain = seconds
        frozen = paused
        nowBtn.setLabel("下一集", symbol: "play.fill")
        titleLabel.stringValue = nextLabel.isEmpty ? "下一集" : nextLabel
        countLabel.stringValue = paused ? "已暂停自动连播" : "\(remain) 秒后播放下一集"
        loadStill(stillURL)
        isHidden = false
        timer = Timer.scheduledTimer(withTimeInterval: 1, repeats: true) { [weak self] _ in
            guard let self, !self.frozen else { return }
            self.remain -= 1
            if self.remain <= 0 {
                self.cancel()
                self.onPlayNow?()
            } else {
                self.countLabel.stringValue = "\(self.remain) 秒后播放下一集"
            }
        }
    }

    func cancel() {
        timer?.invalidate()
        timer = nil
        gentleEdMode = false
        isHidden = true
    }
}


/// 跳过片头实时进度胶囊（融合 sashimi-apple 扫过进度填充 + Fladder 7 秒自动变淡 + animeko 自动跳过前可取消倒计时）。
final class CinemaSkipIntroPill: CinemaGlassBox {
    var onSkip: (() -> Void)?
    var onCancelAutoSkip: (() -> Void)?

    private let fillView = NSView()
    private let iconView = NSImageView()
    private let label = NSTextField(labelWithString: "跳过片头")
    private let cancelBtn = PillButton(title: "取消", tip: "本集不自动跳过片头", height: 22)
    private var progress: CGFloat = 0
    private var hovering = false { didSet { refreshAlpha() } }
    private var chromeVisible = true { didSet { refreshAlpha() } }
    private var dimmedAfterIdle = false { didSet { refreshAlpha() } }
    private var isCountdownMode = false
    private var shownAt: Date?
    private var dimTimer: Timer?

    override var acceptsFirstResponder: Bool { false }

    init() {
        super.init(radius: 17, tintAlpha: 0.64)
        isHidden = true

        fillView.wantsLayer = true
        fillView.layer?.backgroundColor = cinemaAmber.withAlphaComponent(0.42).cgColor
        addSubview(fillView)

        let cfg = NSImage.SymbolConfiguration(pointSize: 12, weight: .semibold)
        iconView.image = NSImage(systemSymbolName: "forward.frame.fill", accessibilityDescription: "跳过片头")?.withSymbolConfiguration(cfg)
        iconView.contentTintColor = .white
        iconView.translatesAutoresizingMaskIntoConstraints = false

        label.font = .monospacedDigitSystemFont(ofSize: 12.5, weight: .semibold)
        label.textColor = .white
        label.lineBreakMode = .byTruncatingTail

        cancelBtn.isHidden = true
        cancelBtn.onPress = { [weak self] in self?.onCancelAutoSkip?() }

        let row = NSStackView(views: [iconView, label, cancelBtn])
        row.spacing = 7
        row.alignment = .centerY
        row.translatesAutoresizingMaskIntoConstraints = false
        addSubview(row)

        NSLayoutConstraint.activate([
            heightAnchor.constraint(equalToConstant: 34),
            row.leadingAnchor.constraint(equalTo: leadingAnchor, constant: 13),
            row.trailingAnchor.constraint(equalTo: trailingAnchor, constant: -12),
            row.centerYAnchor.constraint(equalTo: centerYAnchor),
        ])
    }
    required init?(coder: NSCoder) { fatalError() }

    override func layout() {
        super.layout()
        let clamped = max(0, min(1, progress))
        fillView.frame = NSRect(x: 0, y: 0, width: bounds.width * clamped, height: bounds.height)
    }

    override func updateTrackingAreas() {
        super.updateTrackingAreas()
        trackingAreas.forEach(removeTrackingArea)
        addTrackingArea(NSTrackingArea(rect: bounds, options: [.mouseEnteredAndExited, .activeAlways], owner: self))
    }
    override func mouseEntered(with e: NSEvent) { hovering = true }
    override func mouseExited(with e: NSEvent) { hovering = false }
    override func mouseDown(with e: NSEvent) {
        let p = cancelBtn.convert(e.locationInWindow, from: nil)
        if !cancelBtn.isHidden && cancelBtn.bounds.contains(p) {
            onCancelAutoSkip?()
            return
        }
        onSkip?()
    }

    func setChromeVisible(_ visible: Bool) {
        chromeVisible = visible
    }

    /// 常规模式：显示剩余片头倒计时与实时推进填充，出现 7 秒且控制栏隐藏时自动淡到 0.35 不挡画面。
    func updateManual(remaining: Double, progress frac: Double) {
        let wasHidden = isHidden
        isCountdownMode = false
        cancelBtn.isHidden = true
        let rem = max(1, Int(remaining.rounded(.up)))
        label.stringValue = "跳过片头 · \(cinemaFmtTime(Double(rem)))"
        progress = CGFloat(max(0, min(1, frac)))
        needsLayout = true
        if wasHidden {
            isHidden = false
            dimmedAfterIdle = false
            shownAt = Date()
            scheduleIdleDim()
        }
        refreshAlpha()
    }

    /// 自动跳过预提示模式（对照 animeko 5 秒可取消预跳过）。
    func updateAutoCountdown(secondsLeft: Int, progress frac: Double) {
        dimTimer?.invalidate()
        dimmedAfterIdle = false
        isCountdownMode = true
        cancelBtn.isHidden = false
        label.stringValue = "\(max(1, secondsLeft)) 秒后跳过片头"
        progress = CGFloat(max(0, min(1, frac)))
        needsLayout = true
        isHidden = false
        refreshAlpha()
    }

    func hidePill() {
        dimTimer?.invalidate()
        dimTimer = nil
        shownAt = nil
        dimmedAfterIdle = false
        isCountdownMode = false
        isHidden = true
    }

    private func scheduleIdleDim() {
        dimTimer?.invalidate()
        dimTimer = Timer.scheduledTimer(withTimeInterval: 7.0, repeats: false) { [weak self] _ in
            guard let self, !self.isHidden, !self.isCountdownMode else { return }
            self.dimmedAfterIdle = true
        }
    }

    private func refreshAlpha() {
        guard !isHidden else { return }
        let target: CGFloat = (hovering || chromeVisible || isCountdownMode || !dimmedAfterIdle) ? 1.0 : 0.35
        guard abs(alphaValue - target) > 0.02 else { return }
        let dur = NSWorkspace.shared.accessibilityDisplayShouldReduceMotion ? 0 : 0.22
        NSAnimationContext.runAnimationGroup { $0.duration = dur; animator().alphaValue = target }
    }
}

/// 截图交互浮卡（对照 animeko PlayerScreenshotOverlay：左下角缩略图 + 一键复制剪贴板 / 访达显示 + 悬停保活）。
final class CinemaScreenshotToast: CinemaGlassBox {
    var onCopy: ((URL, NSImage) -> Void)?
    var onReveal: ((URL) -> Void)?
    var onOpen: ((URL) -> Void)?

    private let thumbView = CinemaBackdropImageView()
    private let titleLabel = NSTextField(labelWithString: "已保存截图")
    private let copyBtn = PillButton(title: "复制", symbol: "doc.on.doc", tip: "复制截图到剪贴板", height: 24)
    private let revealBtn = PillButton(title: "访达", symbol: "folder", tip: "在访达中显示", height: 24)
    private var fileURL: URL?
    private var previewImage: NSImage?
    private var hovering = false
    private var dismissTimer: Timer?

    override var acceptsFirstResponder: Bool { false }

    init() {
        super.init(radius: 14, tintAlpha: 0.72)
        isHidden = true
        alphaValue = 0

        thumbView.imageScaling = .scaleAxesIndependently
        thumbView.wantsLayer = true
        thumbView.layer?.cornerRadius = 8
        thumbView.layer?.cornerCurve = .continuous
        thumbView.layer?.masksToBounds = true
        thumbView.translatesAutoresizingMaskIntoConstraints = false
        NSLayoutConstraint.activate([
            thumbView.widthAnchor.constraint(equalToConstant: 120),
            thumbView.heightAnchor.constraint(equalToConstant: 68),
        ])

        titleLabel.font = .systemFont(ofSize: 12, weight: .semibold)
        titleLabel.textColor = .white

        copyBtn.onPress = { [weak self] in
            guard let self, let u = self.fileURL, let img = self.previewImage else { return }
            self.onCopy?(u, img)
        }
        revealBtn.onPress = { [weak self] in
            guard let self, let u = self.fileURL else { return }
            self.onReveal?(u)
        }

        let btnRow = NSStackView(views: [copyBtn, revealBtn])
        btnRow.spacing = 6
        let rightCol = NSStackView(views: [titleLabel, btnRow])
        rightCol.orientation = .vertical
        rightCol.alignment = .leading
        rightCol.spacing = 8

        let row = NSStackView(views: [thumbView, rightCol])
        row.alignment = .centerY
        row.spacing = 10
        row.translatesAutoresizingMaskIntoConstraints = false
        addSubview(row)

        NSLayoutConstraint.activate([
            row.leadingAnchor.constraint(equalTo: leadingAnchor, constant: 10),
            row.trailingAnchor.constraint(equalTo: trailingAnchor, constant: -12),
            row.topAnchor.constraint(equalTo: topAnchor, constant: 10),
            row.bottomAnchor.constraint(equalTo: bottomAnchor, constant: -10),
        ])
    }
    required init?(coder: NSCoder) { fatalError() }

    override func updateTrackingAreas() {
        super.updateTrackingAreas()
        trackingAreas.forEach(removeTrackingArea)
        addTrackingArea(NSTrackingArea(rect: bounds, options: [.mouseEnteredAndExited, .activeAlways], owner: self))
    }
    override func mouseEntered(with e: NSEvent) {
        hovering = true
        dismissTimer?.invalidate()
    }
    override func mouseExited(with e: NSEvent) {
        hovering = false
        scheduleDismiss(after: 2.2)
    }
    override func mouseDown(with e: NSEvent) {
        let p = thumbView.convert(e.locationInWindow, from: nil)
        if thumbView.bounds.contains(p), let u = fileURL {
            onOpen?(u)
        }
    }

    func show(file: URL, image: NSImage) {
        fileURL = file
        previewImage = image
        thumbView.image = image
        titleLabel.stringValue = "截图已保存"
        isHidden = false
        let dur = NSWorkspace.shared.accessibilityDisplayShouldReduceMotion ? 0 : 0.16
        NSAnimationContext.runAnimationGroup { $0.duration = dur; animator().alphaValue = 1 }
        scheduleDismiss(after: 5.5)
    }

    func markCopied() {
        titleLabel.stringValue = "已复制到剪贴板"
        scheduleDismiss(after: 2.2)
    }

    func hideNow() {
        dismissTimer?.invalidate()
        dismissTimer = nil
        isHidden = true
        alphaValue = 0
    }

    private func scheduleDismiss(after seconds: Double) {
        dismissTimer?.invalidate()
        guard !hovering else { return }
        dismissTimer = Timer.scheduledTimer(withTimeInterval: seconds, repeats: false) { [weak self] _ in
            guard let self, !self.hovering else { return }
            let dur = NSWorkspace.shared.accessibilityDisplayShouldReduceMotion ? 0 : 0.20
            NSAnimationContext.runAnimationGroup({ $0.duration = dur; self.animator().alphaValue = 0 }, completionHandler: { [weak self] in
                if self?.alphaValue == 0 { self?.isHidden = true }
            })
        }
    }
}

/// 右侧清爽观影面板（宽 352pt：选集 · 音轨 · 字幕 · 弹幕 · 播放，常用高频一级呈现，低频参数折叠）。
enum CinemaPanelTab: String, CaseIterable {
    case episodes = "选集"
    case audio = "音轨"
    case subtitles = "字幕"
    case danmaku = "弹幕"
    case picture = "播放"
}

final class CinemaSearchField: NSTextField, NSTextFieldDelegate {
    var onSubmit: ((String) -> Void)?
    var onEscape: (() -> Void)?

    init(placeholder: String) {
        super.init(frame: .zero)
        placeholderString = placeholder
        isBordered = false
        drawsBackground = true
        backgroundColor = NSColor.white.withAlphaComponent(0.09)
        textColor = .white
        font = .systemFont(ofSize: 12.5, weight: .regular)
        focusRingType = .none
        wantsLayer = true
        layer?.cornerRadius = 8
        layer?.cornerCurve = .continuous
        delegate = self
        translatesAutoresizingMaskIntoConstraints = false
        heightAnchor.constraint(equalToConstant: 28).isActive = true
    }
    required init?(coder: NSCoder) { fatalError() }

    func control(_ control: NSControl, textView: NSTextView, doCommandBy commandSelector: Selector) -> Bool {
        if textView.hasMarkedText() { return false } // 中日文输入法组字保护
        if commandSelector == #selector(NSResponder.insertNewline(_:)) {
            onSubmit?(stringValue.trimmingCharacters(in: .whitespacesAndNewlines))
            return true
        }
        if commandSelector == #selector(NSResponder.cancelOperation(_:)) {
            onEscape?()
            return true
        }
        return false
    }
}

private final class EpisodeStillRow: NSView {
    private let onClick: () -> Void
    private let isCurrent: Bool
    private var hovering = false { didSet { refreshBg() } }
    private var pressedInside = false
    override var acceptsFirstResponder: Bool { false }

    init(ep: CinemaEpisodeItem, current: Bool, onClick: @escaping () -> Void) {
        self.onClick = onClick
        self.isCurrent = current
        super.init(frame: .zero)
        wantsLayer = true
        layer?.cornerRadius = 10
        layer?.cornerCurve = .continuous
        translatesAutoresizingMaskIntoConstraints = false

        let artWrap = NSView()
        artWrap.wantsLayer = true
        artWrap.layer?.cornerRadius = 7
        artWrap.layer?.cornerCurve = .continuous
        artWrap.layer?.masksToBounds = true
        artWrap.layer?.backgroundColor = NSColor.white.withAlphaComponent(0.06).cgColor
        artWrap.translatesAutoresizingMaskIntoConstraints = false
        NSLayoutConstraint.activate([
            artWrap.widthAnchor.constraint(equalToConstant: 100),
            artWrap.heightAnchor.constraint(equalToConstant: 56),
        ])

        let imgView = CinemaBackdropImageView()
        imgView.imageScaling = .scaleAxesIndependently
        imgView.translatesAutoresizingMaskIntoConstraints = false
        imgView.setContentCompressionResistancePriority(.init(1), for: .horizontal)
        imgView.setContentCompressionResistancePriority(.init(1), for: .vertical)
        artWrap.addSubview(imgView)
        NSLayoutConstraint.activate([
            imgView.leadingAnchor.constraint(equalTo: artWrap.leadingAnchor),
            imgView.trailingAnchor.constraint(equalTo: artWrap.trailingAnchor),
            imgView.topAnchor.constraint(equalTo: artWrap.topAnchor),
            imgView.bottomAnchor.constraint(equalTo: artWrap.bottomAnchor),
        ])
        if !ep.still.isEmpty, let u = CinemaImageBridge.shared.url(ep.still) {
            imgView.sd_setImage(
                with: u,
                placeholderImage: nil,
                options: [.handleCookies, .retryFailed, .scaleDownLargeImages],
                context: [.imageThumbnailPixelSize: NSValue(size: CGSize(width: 200, height: 112))]
            )
        }
        if !ep.played && ep.percent >= 2 {
            let barBg = NSView()
            barBg.wantsLayer = true
            barBg.layer?.backgroundColor = NSColor.white.withAlphaComponent(0.28).cgColor
            barBg.translatesAutoresizingMaskIntoConstraints = false
            let barFill = NSView()
            barFill.wantsLayer = true
            barFill.layer?.backgroundColor = NSColor.white.withAlphaComponent(0.95).cgColor
            barFill.translatesAutoresizingMaskIntoConstraints = false
            artWrap.addSubview(barBg)
            barBg.addSubview(barFill)
            NSLayoutConstraint.activate([
                barBg.leadingAnchor.constraint(equalTo: artWrap.leadingAnchor),
                barBg.trailingAnchor.constraint(equalTo: artWrap.trailingAnchor),
                barBg.bottomAnchor.constraint(equalTo: artWrap.bottomAnchor),
                barBg.heightAnchor.constraint(equalToConstant: 2.5),
                barFill.leadingAnchor.constraint(equalTo: barBg.leadingAnchor),
                barFill.topAnchor.constraint(equalTo: barBg.topAnchor),
                barFill.bottomAnchor.constraint(equalTo: barBg.bottomAnchor),
                barFill.widthAnchor.constraint(equalTo: barBg.widthAnchor, multiplier: CGFloat(min(1, max(0.04, ep.percent / 100)))),
            ])
        }

        let num = ep.episode.map { String(format: "%02d", $0) } ?? "·"
        let title = NSTextField(labelWithString: "\(num)  \(ep.name.isEmpty ? ep.label : ep.name)")
        title.font = .monospacedDigitSystemFont(ofSize: 12.5, weight: current ? .semibold : .medium)
        title.textColor = current ? .white : (ep.played ? NSColor.white.withAlphaComponent(0.54) : NSColor.white.withAlphaComponent(0.92))
        title.lineBreakMode = .byTruncatingTail

        var subParts: [String] = []
        if let rt = ep.runtime, rt > 0 { subParts.append("\(max(1, rt / 60)) 分钟") }
        if current { subParts.append("正在播放") }
        else if ep.played { subParts.append("已看") }
        let meta = NSTextField(labelWithString: subParts.joined(separator: " · "))
        meta.font = .systemFont(ofSize: 11, weight: .regular)
        meta.textColor = NSColor.white.withAlphaComponent(0.46)

        let textCol = NSStackView(views: [title, meta])
        textCol.orientation = .vertical
        textCol.alignment = .leading
        textCol.spacing = 3

        let row = NSStackView(views: [artWrap, textCol])
        row.alignment = .centerY
        row.spacing = 10
        row.translatesAutoresizingMaskIntoConstraints = false
        addSubview(row)
        NSLayoutConstraint.activate([
            row.leadingAnchor.constraint(equalTo: leadingAnchor, constant: 8),
            row.trailingAnchor.constraint(equalTo: trailingAnchor, constant: -8),
            row.topAnchor.constraint(equalTo: topAnchor, constant: 6),
            row.bottomAnchor.constraint(equalTo: bottomAnchor, constant: -6),
        ])
        refreshBg()
    }
    required init?(coder: NSCoder) { fatalError() }

    private func refreshBg() {
        if isCurrent { layer?.backgroundColor = NSColor.white.withAlphaComponent(0.16).cgColor }
        else { layer?.backgroundColor = NSColor.white.withAlphaComponent(hovering ? 0.09 : 0).cgColor }
    }
    override func updateTrackingAreas() {
        super.updateTrackingAreas()
        trackingAreas.forEach(removeTrackingArea)
        addTrackingArea(NSTrackingArea(rect: bounds, options: [.mouseEnteredAndExited, .activeAlways], owner: self))
    }
    override func mouseEntered(with e: NSEvent) { hovering = true }
    override func mouseExited(with e: NSEvent) { hovering = false; pressedInside = false }
    override func mouseDown(with e: NSEvent) { pressedInside = true }
    override func mouseUp(with e: NSEvent) {
        defer { pressedInside = false }
        if pressedInside && bounds.contains(convert(e.locationInWindow, from: nil)) { onClick() }
    }
}


final class ChapterRow: NSView {
    private let onClick: () -> Void
    private let isCurrent: Bool
    private var hovering = false { didSet { refreshBg() } }
    private var pressedInside = false
    override var acceptsFirstResponder: Bool { false }

    init(time: Double, title: String, current: Bool, onClick: @escaping () -> Void) {
        self.onClick = onClick
        self.isCurrent = current
        super.init(frame: .zero)
        wantsLayer = true
        layer?.cornerRadius = 9
        layer?.cornerCurve = .continuous
        translatesAutoresizingMaskIntoConstraints = false

        let timeLbl = NSTextField(labelWithString: cinemaFmtTime(time))
        timeLbl.font = .monospacedDigitSystemFont(ofSize: 12, weight: .semibold)
        timeLbl.textColor = current ? cinemaAmber : NSColor.white.withAlphaComponent(0.56)
        timeLbl.setContentHuggingPriority(.required, for: .horizontal)

        let titleLbl = NSTextField(labelWithString: title.isEmpty ? "章节" : title)
        titleLbl.font = .systemFont(ofSize: 12.5, weight: current ? .semibold : .medium)
        titleLbl.textColor = current ? .white : NSColor.white.withAlphaComponent(0.86)
        titleLbl.lineBreakMode = .byTruncatingTail

        let row = NSStackView(views: [timeLbl, titleLbl])
        row.alignment = .centerY
        row.spacing = 10
        row.translatesAutoresizingMaskIntoConstraints = false
        addSubview(row)
        NSLayoutConstraint.activate([
            row.leadingAnchor.constraint(equalTo: leadingAnchor, constant: 10),
            row.trailingAnchor.constraint(equalTo: trailingAnchor, constant: -10),
            row.topAnchor.constraint(equalTo: topAnchor, constant: 8),
            row.bottomAnchor.constraint(equalTo: bottomAnchor, constant: -8),
        ])
        refreshBg()
    }
    required init?(coder: NSCoder) { fatalError() }

    private func refreshBg() {
        if isCurrent { layer?.backgroundColor = NSColor.white.withAlphaComponent(0.15).cgColor }
        else { layer?.backgroundColor = NSColor.white.withAlphaComponent(hovering ? 0.08 : 0).cgColor }
    }
    override func updateTrackingAreas() {
        super.updateTrackingAreas()
        trackingAreas.forEach(removeTrackingArea)
        addTrackingArea(NSTrackingArea(rect: bounds, options: [.mouseEnteredAndExited, .activeAlways], owner: self))
    }
    override func mouseEntered(with e: NSEvent) { hovering = true }
    override func mouseExited(with e: NSEvent) { hovering = false; pressedInside = false }
    override func mouseDown(with e: NSEvent) { pressedInside = true }
    override func mouseUp(with e: NSEvent) {
        defer { pressedInside = false }
        if pressedInside && bounds.contains(convert(e.locationInWindow, from: nil)) { onClick() }
    }
}

/// 弹幕时间轴可点击行（左键直跳高能时刻，右键一键屏蔽此词）。
final class DanmakuBrowseRow: NSView {
    private let onSeek: () -> Void
    private let onBlock: () -> Void
    private var hovering = false { didSet { layer?.backgroundColor = NSColor.white.withAlphaComponent(hovering ? 0.09 : 0.03).cgColor } }
    private var pressedInside = false
    override var acceptsFirstResponder: Bool { false }

    init(time: Double, text: String, onSeek: @escaping () -> Void, onBlock: @escaping () -> Void) {
        self.onSeek = onSeek
        self.onBlock = onBlock
        super.init(frame: .zero)
        wantsLayer = true
        layer?.cornerRadius = 7
        layer?.cornerCurve = .continuous
        layer?.backgroundColor = NSColor.white.withAlphaComponent(0.03).cgColor
        translatesAutoresizingMaskIntoConstraints = false

        let tLbl = NSTextField(labelWithString: cinemaFmtTime(time))
        tLbl.font = .monospacedDigitSystemFont(ofSize: 11, weight: .medium)
        tLbl.textColor = NSColor.white.withAlphaComponent(0.48)
        tLbl.setContentHuggingPriority(.required, for: .horizontal)

        let sLbl = NSTextField(labelWithString: text)
        sLbl.font = .systemFont(ofSize: 12, weight: .regular)
        sLbl.textColor = NSColor.white.withAlphaComponent(0.88)
        sLbl.lineBreakMode = .byTruncatingTail

        let row = NSStackView(views: [tLbl, sLbl])
        row.alignment = .centerY
        row.spacing = 8
        row.translatesAutoresizingMaskIntoConstraints = false
        addSubview(row)
        NSLayoutConstraint.activate([
            row.leadingAnchor.constraint(equalTo: leadingAnchor, constant: 8),
            row.trailingAnchor.constraint(equalTo: trailingAnchor, constant: -8),
            row.topAnchor.constraint(equalTo: topAnchor, constant: 5),
            row.bottomAnchor.constraint(equalTo: bottomAnchor, constant: -5),
        ])
    }
    required init?(coder: NSCoder) { fatalError() }

    override func updateTrackingAreas() {
        super.updateTrackingAreas()
        trackingAreas.forEach(removeTrackingArea)
        addTrackingArea(NSTrackingArea(rect: bounds, options: [.mouseEnteredAndExited, .activeAlways], owner: self))
    }
    override func mouseEntered(with e: NSEvent) { hovering = true }
    override func mouseExited(with e: NSEvent) { hovering = false; pressedInside = false }
    override func mouseDown(with e: NSEvent) { pressedInside = true }
    override func mouseUp(with e: NSEvent) {
        defer { pressedInside = false }
        if pressedInside && bounds.contains(convert(e.locationInWindow, from: nil)) { onSeek() }
    }
    override func rightMouseDown(with e: NSEvent) {
        let menu = NSMenu()
        let item = NSMenuItem(title: "屏蔽这条弹幕关键词", action: #selector(handleBlock), keyEquivalent: "")
        item.target = self
        menu.addItem(item)
        NSMenu.popUpContextMenu(menu, with: e, for: self)
    }
    @objc private func handleBlock() { onBlock() }
}

/// 自动换行流式芯片容器（彻底消灭 addChipRow 水平溢出裁切）。
final class FlowChipContainerView: NSView {
    private let chips: [NSView]
    private let spacing: CGFloat
    private let lineSpacing: CGFloat
    private var lastLayoutWidth: CGFloat = 324

    override var isFlipped: Bool { true }
    override var acceptsFirstResponder: Bool { false }

    init(chips: [NSView], spacing: CGFloat = 6, lineSpacing: CGFloat = 6) {
        self.chips = chips
        self.spacing = spacing
        self.lineSpacing = lineSpacing
        super.init(frame: .zero)
        translatesAutoresizingMaskIntoConstraints = false
        for c in chips {
            c.translatesAutoresizingMaskIntoConstraints = true
            addSubview(c)
        }
    }
    required init?(coder: NSCoder) { fatalError() }

    private func computeLayout(for maxWidth: CGFloat) -> (frames: [NSRect], totalHeight: CGFloat) {
        let usableW = max(120, maxWidth)
        var curX: CGFloat = 0
        var curY: CGFloat = 0
        var rowH: CGFloat = 0
        var rects: [NSRect] = []
        rects.reserveCapacity(chips.count)

        for c in chips {
            var sz = c.intrinsicContentSize
            if sz.width <= 0 || sz.height <= 0 {
                sz = c.fittingSize
            }
            let w = min(usableW, max(28, ceil(sz.width)))
            let h = max(22, ceil(sz.height))
            if curX > 0 && curX + w > usableW + 0.5 {
                curX = 0
                curY += rowH + lineSpacing
                rowH = 0
            }
            rects.append(NSRect(x: curX, y: curY, width: w, height: h))
            curX += w + spacing
            rowH = max(rowH, h)
        }
        return (rects, curY + rowH)
    }

    override var intrinsicContentSize: NSSize {
        let (_, totalH) = computeLayout(for: lastLayoutWidth)
        return NSSize(width: NSView.noIntrinsicMetric, height: totalH)
    }

    override func layout() {
        super.layout()
        let w = bounds.width > 40 ? bounds.width : lastLayoutWidth
        if abs(w - lastLayoutWidth) > 1 {
            lastLayoutWidth = w
            invalidateIntrinsicContentSize()
        }
        let (frames, _) = computeLayout(for: w)
        for (idx, c) in chips.enumerated() where idx < frames.count {
            c.frame = frames[idx]
        }
    }
}

final class CinemaInspectorPanel: CinemaGlassBox {
    var activeTab: CinemaPanelTab = .episodes { didSet { syncTabButtons(); onSwitchTab?(activeTab) } }
    var onSwitchTab: ((CinemaPanelTab) -> Void)?
    var onClose: (() -> Void)?

    private var tabBtns: [CinemaPanelTab: PillButton] = [:]
    private let scroll = NSScrollView()
    let bodyStack = NSStackView()

    override var acceptsFirstResponder: Bool { false }

    init() {
        super.init(radius: 18, tintAlpha: 0.68)
        isHidden = true

        let tabBar = NSStackView()
        tabBar.spacing = 4
        for t in CinemaPanelTab.allCases {
            let b = PillButton(title: t.rawValue, height: 26)
            b.onPress = { [weak self] in self?.activeTab = t }
            tabBtns[t] = b
            tabBar.addArrangedSubview(b)
        }
        let closeBtn = IconButton(symbol: "xmark", tip: "收起面板（Esc）", size: 28, symbolPt: 12.5)
        closeBtn.onPress = { [weak self] in self?.onClose?() }
        let head = NSStackView(views: [tabBar, NSView(), closeBtn])
        head.alignment = .centerY
        head.translatesAutoresizingMaskIntoConstraints = false
        addSubview(head)

        bodyStack.orientation = .vertical
        bodyStack.alignment = .leading
        bodyStack.spacing = 10
        bodyStack.translatesAutoresizingMaskIntoConstraints = false

        let clip = FlippedClipView()
        clip.translatesAutoresizingMaskIntoConstraints = false
        clip.addSubview(bodyStack)
        scroll.drawsBackground = false
        scroll.hasVerticalScroller = true
        scroll.autohidesScrollers = true
        scroll.documentView = clip
        scroll.translatesAutoresizingMaskIntoConstraints = false
        addSubview(scroll)

        NSLayoutConstraint.activate([
            head.leadingAnchor.constraint(equalTo: leadingAnchor, constant: 14),
            head.trailingAnchor.constraint(equalTo: trailingAnchor, constant: -12),
            head.topAnchor.constraint(equalTo: topAnchor, constant: 12),
            scroll.leadingAnchor.constraint(equalTo: leadingAnchor, constant: 12),
            scroll.trailingAnchor.constraint(equalTo: trailingAnchor, constant: -12),
            scroll.topAnchor.constraint(equalTo: head.bottomAnchor, constant: 10),
            scroll.bottomAnchor.constraint(equalTo: bottomAnchor, constant: -12),
            bodyStack.leadingAnchor.constraint(equalTo: clip.leadingAnchor),
            bodyStack.trailingAnchor.constraint(equalTo: clip.trailingAnchor),
            bodyStack.topAnchor.constraint(equalTo: clip.topAnchor),
            bodyStack.bottomAnchor.constraint(equalTo: clip.bottomAnchor),
            clip.widthAnchor.constraint(equalTo: scroll.widthAnchor),
        ])
        syncTabButtons()
    }
    required init?(coder: NSCoder) { fatalError() }

    var currentScrollY: CGFloat {
        scroll.contentView.bounds.origin.y
    }

    func restoreScrollY(_ y: CGFloat) {
        layoutSubtreeIfNeeded()
        scroll.documentView?.layoutSubtreeIfNeeded()
        let docH = scroll.documentView?.bounds.height ?? 0
        let visH = scroll.contentView.bounds.height
        let maxY = max(0, docH - visH)
        let clamped = max(0, min(maxY, y))
        scroll.contentView.scroll(to: NSPoint(x: 0, y: clamped))
        scroll.reflectScrolledClipView(scroll.contentView)
    }

    func setEpisodesVisible(_ hasEpisodes: Bool) {
        tabBtns[.episodes]?.isHidden = !hasEpisodes
        if !hasEpisodes && activeTab == .episodes {
            activeTab = .audio
        }
    }

    func setChaptersVisible(_ hasChapters: Bool) {
        // 章节已收纳进「播放」一级面板，保持 5 枚核心观影页签清爽不膨胀
        _ = hasChapters
    }

    private func syncTabButtons() {
        for (t, b) in tabBtns { b.setActive(t == activeTab) }
    }

    func clearBody() {
        bodyStack.arrangedSubviews.forEach { $0.removeFromSuperview() }
    }

    func addSectionTitle(_ text: String) {
        let lbl = NSTextField(labelWithString: text)
        lbl.font = .systemFont(ofSize: 11.5, weight: .semibold)
        lbl.textColor = NSColor.white.withAlphaComponent(0.50)
        bodyStack.addArrangedSubview(lbl)
    }

    func addChipRow(_ chips: [NSView]) {
        guard !chips.isEmpty else { return }
        let flow = FlowChipContainerView(chips: chips, spacing: 6, lineSpacing: 6)
        addFullWidth(flow)
    }

    func addFullWidth(_ view: NSView) {
        bodyStack.addArrangedSubview(view)
        view.widthAnchor.constraint(equalTo: bodyStack.widthAnchor).isActive = true
    }

    func populateEpisodes(_ episodes: [CinemaEpisodeItem], currentId: String, onSelect: @escaping (String) -> Void) {
        clearBody()
        var curView: NSView?
        for ep in episodes {
            let isCur = ep.id == currentId
            let row = EpisodeStillRow(ep: ep, current: isCur) { onSelect(ep.id) }
            addFullWidth(row)
            if isCur { curView = row }
        }
        if let curView {
            DispatchQueue.main.async { [weak self, weak curView] in
                guard let self, let curView else { return }
                self.scroll.documentView?.layoutSubtreeIfNeeded()
                curView.scrollToVisible(curView.bounds.insetBy(dx: 0, dy: -48))
            }
        }
    }
}

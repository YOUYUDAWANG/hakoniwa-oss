import AppKit
import AVKit
import Libmpv
import MediaPlayer
import SDWebImage

// 放映厅原生播放界面（2026-11-27 重构）：
// - 骨架对标 Apple TV+ / 音栖：起播剧照柔和过渡、底部居中悬浮真毛玻璃胶囊栏、中央图标脉冲微反馈；
// - 右侧统一 352pt 四合一玻璃面板（选集带剧照 / 字幕 / 弹幕选源与微调 / 画面与超分），彻底消灭零散弹窗与 NSAlert；
// - 单向干净按键消费，彻底根除响应链递归闪退。

enum AspectPreset: Int, CaseIterable {
    case fit = 0, fill, r16x9, r4x3
    var label: String {
        switch self {
        case .fit: return "原始"
        case .fill: return "撑满"
        case .r16x9: return "16:9"
        case .r4x3: return "4:3"
        }
    }
}

/// 无固有尺寸的剧照铺底视图：防止 1600×900+ 的起播剧照凭默认 compression resistance 撑宽整个播放视图导致控件整体右偏。
final class CinemaBackdropImageView: NSImageView {
    override var intrinsicContentSize: NSSize {
        NSSize(width: NSView.noIntrinsicMetric, height: NSView.noIntrinsicMetric)
    }
}

@MainActor
final class CinemaPlaybackPreferences {
    private let defaults: UserDefaults
    private var pending: (series: String, item: String, offset: Double)?
    private var timer: Task<Void, Never>?
    var syncOffset: ((String, String, Double) -> Void)?

    init(defaults: UserDefaults = .standard) {
        self.defaults = defaults
    }

    func saveVolume(_ volume: Double) {
        defaults.set(volume, forKey: "cinema.volume")
    }

    func saveOffset(series: String, item: String, offset: Double) {
        let key = "cinema.subDelay.\(item)"
        if abs(offset) < 0.01 { defaults.removeObject(forKey: key) }
        else { defaults.set(offset, forKey: key) }

        if let pending, pending.item != item || pending.series != series { flush() }
        guard !series.isEmpty else { return }
        pending = (series, item, offset)
        timer?.cancel()
        timer = Task { [weak self] in
            do { try await Task.sleep(for: .milliseconds(600)) } catch { return }
            self?.flush()
        }
    }

    func flush() {
        timer?.cancel()
        timer = nil
        guard let value = pending else { return }
        pending = nil
        syncOffset?(value.series, value.item, value.offset)
    }
}

final class CinemaPlayerView: NSView {
    private static let endTimeFormatter: DateFormatter = {
        let df = DateFormatter()
        df.dateFormat = "HH:mm"
        return df
    }()

    static func formatBufferSpeed(_ bps: Int64) -> String {
        guard bps > 0 else { return "缓冲中…" }
        let d = Double(bps)
        if d >= 1024 * 1024 {
            return String(format: "%.1f MB/s", d / (1024 * 1024))
        }
        if d >= 1024 {
            return String(format: "%.0f KB/s", d / 1024)
        }
        return "\(bps) B/s"
    }

    var onEvent: (([String: Any]) -> Void)?
    var onWillClose: (() -> Void)?
    var onClosed: (() -> Void)?
    var onToggleFullscreen: (() -> Void)?
    var onToggleFloatOnTop: (() -> Void)?
    var onToggleMiniMode: (() -> Void)?
    var onChromeVisibilityChanged: ((Bool) -> Void)?
    var onVideoSizeChanged: ((NSSize) -> Void)?

    private let videoView = MPVMetalVideoView()
    let core: MPVCore
    private let thumbnailer = CinemaThumbnailer()
    private var thumbnailTask: Task<Void, Never>?
    private let backdropWrap = NSView()
    private let backdropImage = CinemaBackdropImageView()
    let danmakuView = CinemaDanmakuView()
    private let chrome = ChromeContainerView()

    // 顶栏（极简无底片）
    private let seriesLabel = NSTextField(labelWithString: "")
    private let titleLabel = NSTextField(labelWithString: "")
    private let telemetryBtn = PillButton(title: "", tip: "实时码率与网络加载速度（点击或按 I 固定详细浮层）", height: 24)
    private let episodesTopBtn = IconButton(symbol: "rectangle.stack", tip: "选集（E）", size: 34, symbolPt: 14.5)
    private let miniBtn = IconButton(symbol: "pip.enter", tip: "迷你悬浮小窗（⇧T）", size: 34, symbolPt: 14)
    private let floatBtn = IconButton(symbol: "pin", tip: "窗口置顶（T）", size: 34, symbolPt: 14)
    private let panelBtn = IconButton(symbol: "slider.horizontal.3", tip: "音轨 / 字幕 / 弹幕 / 播放设置", size: 34, symbolPt: 15)

    // 底部悬浮真毛玻璃播放胶囊
    private let bottomDock = CinemaGlassBox(radius: 22, tintAlpha: 0.60)
    private let elapsedLabel = NSTextField(labelWithString: "0:00")
    private let remainBtn = NSButton(title: "0:00", target: nil, action: nil)
    let seekBar = SeekBar()
    private let muteBtn = IconButton(symbol: "speaker.wave.2.fill", tip: "静音（M）", size: 32, symbolPt: 14)
    private let volumeBar = VolumeBar()
    private let speedBtn = PillButton(title: "1×", tip: "选择播放倍速（[ / ]）", height: 24)
    private let prevBtn = IconButton(symbol: "backward.end.fill", tip: "上一集（P）", size: 34, symbolPt: 14)
    private let rewindBtn = IconButton(symbol: "gobackward.10", tip: "快退 10 秒（←）", size: 36, symbolPt: 16)
    private let playBtn = IconButton(symbol: "play.fill", tip: "播放 / 暂停（空格）", size: 44, symbolPt: 23)
    private let forwardBtn = IconButton(symbol: "goforward.10", tip: "快进 10 秒（→，长按 2×）", size: 36, symbolPt: 16)
    private let nextBtn = IconButton(symbol: "forward.end.fill", tip: "下一集（N）", size: 34, symbolPt: 14)
    private let askBtn = IconButton(symbol: "sparkles.rectangle.stack", tip: "问虹夏当前这句台词（⇧D）", size: 34, symbolPt: 14)
    private let subBtn = IconButton(symbol: "captions.bubble", tip: "字幕与双语设置（C 切换 / 点击展开）", size: 34, symbolPt: 15)
    let danmakuBtn = PillButton(title: "弹", tip: "弹幕开关、不透明度与换源（快捷键 D 开关）", height: 26)
    private let fullBtn = IconButton(symbol: "arrow.up.left.and.arrow.down.right", tip: "全屏（F）", size: 34, symbolPt: 14.5)

    // 浮层与微反馈
    private let centerPulse = CinemaCenterPulse()
    let hud = CinemaHUD()
    private let holdBadge = CinemaHUD()
    let statsBox = CinemaGlassBox(radius: 14, tintAlpha: 0.68)
    private let statsLabel = NSTextField(wrappingLabelWithString: "")
    let inspectorPanel = CinemaInspectorPanel()
    private let nextUpCard = CinemaNextUpCard()
    private let skipIntroPill = CinemaSkipIntroPill()
    private let screenshotToast = CinemaScreenshotToast()
    private let errorCard = CinemaGlassBox(radius: 18, tintAlpha: 0.74)
    private let errorTitle = NSTextField(wrappingLabelWithString: "")
    private let streamActions = NSStackView()
    private let switchActions = NSStackView()
    private var switchAttempt: Int?
    var sessionId: Int? { request?.sessionId }
    var isClosing: Bool { closed }
    private let spinner = NSProgressIndicator()
    private let bufferSpeedLabel = NSTextField(labelWithString: "")

    var topInset: CGFloat {
        didSet {
            guard oldValue != topInset else { return }
            topShadeHeightConstraint?.constant = 96 + topInset
            topStackTopConstraint?.constant = topInset + 14
            holdBadgeTopConstraint?.constant = topInset + 56
            hudTopConstraint?.constant = topInset + 56
            statsTopConstraint?.constant = topInset + 72
            panelTopConstraint?.constant = topInset + 60
        }
    }
    private var topShadeHeightConstraint: NSLayoutConstraint?
    private var topStackTopConstraint: NSLayoutConstraint?
    private var holdBadgeTopConstraint: NSLayoutConstraint?
    private var hudTopConstraint: NSLayoutConstraint?
    private var statsTopConstraint: NSLayoutConstraint?
    private var panelTopConstraint: NSLayoutConstraint?
    private var skipPillBottomConstraint: NSLayoutConstraint?
    private var skipPillTrailingConstraint: NSLayoutConstraint?
    private var nextUpTrailingConstraint: NSLayoutConstraint?
    private var nextUpBottomConstraint: NSLayoutConstraint?
    private var screenshotToastBottomConstraint: NSLayoutConstraint?

    private var singleClickWork: DispatchWorkItem?
    private var cursorHideTimer: Timer?
    private var hudTelemetryTimer: Timer?
    private var fileLoaded = false
    private enum WheelAxis { case horizontal, vertical }
    private var wheelAxis: WheelAxis?
    private var isMenuTracking = false
    private var menuBeginObserver: NSObjectProtocol?
    private var menuEndObserver: NSObjectProtocol?

    var request: CinemaRequest?
    private var subDir: URL?
    private var idleTimer: Timer?
    private var statsTimer: Timer?
    private var rightHoldTimer: Timer?
    private var rightHolding = false
    private var rightHoldFired = false
    private var mouseHoldTimer: Timer?
    private var mouseHolding = false
    private var mouseHoldFired = false
    private var holdResumedFromPause = false
    private var speedBeforeHold: Double = 1.0
    private var volumeSaveWork: DispatchWorkItem?
    private var lastReport = Date.distantPast
    private var lastPaintedSec: Int = -1
    var pos: Double = 0
    private var dur: Double = 0
    private var paused = false, ended = false, closed = false
    private var muted = false, volume: Double = 100
    var speed: Double = 1.0
    private var showRemainingTime = true
    private var previewFraction: Double?
    private var seekHintTask: Task<Void, Never>?
    private(set) var chromeVisible = false
    var hdrOn = false
    var hdrPassthroughEnabled = true
    var toneMappingMode = "auto"
    var videoZoomLevel: Double = 0.0
    var deinterlaceEnabled = false
    var videoBrightness: Double = 0
    var videoContrast: Double = 0
    var videoSaturation: Double = 0
    var videoGamma: Double = 0
    private var currentGamma = "srgb"
    private var currentSigPeak: Double = 1.0
    private var isFullscreen = false
    private var isFloatOnTop = false
    private var isMiniMode = false
    var nightAudioOn = false
    var aspectPreset: AspectPreset = .fit
    var anime4k: Anime4KPreset = .off
    var autoSkipIntro = false
    private var autoSkippedThisEp = false
    private var autoSkipCancelledThisEp = false
    private var autoSkipCountdownStart: Double?
    var holdBoostSpeed: Double = 2.5
    var skipStepSeconds: Double = 85.0
    private var outroCardShownThisEp = false
    private var outroEDCardShownThisEp = false
    private var outroDismissedThisEp = false
    private var retryBudget = CinemaStreamRetryBudget()
    private var lastProgressPos: Double = 0

    // 弹幕与在线字幕面板状态（严格与当前集 ID 绑定）
    var dmLoadingForId = ""
    private var dmLoadedItemId = ""
    var dmMatchedTitle = ""
    var dmEpisodeTitle = ""
    var dmSourceKey = ""
    var dmTotalCount = 0
    var dmLastError = ""
    var dmCandidates: [CinemaDanmakuCandidate] = []
    var dmShowFilterSection = false
    var dmShowBrowseSection = false
    var dmBrowseQuery = ""
    var showSubtitleAdvanced = true
    var showDanmakuAdvanced = true
    var showAdvancedPictureTools = true
    var showChaptersSection = true
    var subSearchLang = "chi"
    var subSearching = false
    var subDownloading = false
    var subSearchItems: [CinemaRemoteSubItem] = []
    var subSearchContextHint = ""
    var subSearchError = ""
    let preferences = CinemaPlaybackPreferences()
    private var showingShortcutGuide = false

    var subScale: Double = 1.0
    var userSubPos: Int = 100
    var subBackBoxOn = false
    var subAssOverrideMode = "scale"
    private var isAssSubtitle = false
    var abState = 0
    var abPointA: Double?
    var abPointB: Double?
    private var sleepActivity: NSObjectProtocol?
    private var mediaCommandTokens: [(MPRemoteCommand, Any)] = []
    private var press: NSEvent?
    private var movableText = false
    private var lastSubPosition = 100
    private var wheelAccumX: CGFloat = 0, wheelAccumY: CGFloat = 0
    private var wheelScrubbing = false, wheelTargetPos: Double = 0
    private var extraSubCounter = 100

    init(topInset: CGFloat) {
        self.topInset = topInset
        self.core = MPVCore(metalLayer: videoView.metalLayer)
        super.init(frame: .zero)
        wantsLayer = true
        layer?.backgroundColor = NSColor(srgbRed: 0.05, green: 0.048, blue: 0.045, alpha: 1).cgColor
        restoreSavedPrefs()
        buildUI()
        chrome.isHidden = true
        chrome.interactive = false
        chrome.alphaValue = 0
        skipIntroPill.setChromeVisible(false)
        skipPillBottomConstraint?.constant = -28
        nextUpBottomConstraint?.constant = -28
        screenshotToastBottomConstraint?.constant = -28
        registerForDraggedTypes([.fileURL])
        core.onEvent = { [weak self] _, ev in self?.handle(ev) }
        videoView.onDrawableSizeChanged = { [weak self] _ in
            self?.core.requestSurfaceResizeWakeup()
        }
        menuBeginObserver = NotificationCenter.default.addObserver(
            forName: NSMenu.didBeginTrackingNotification, object: nil, queue: .main
        ) { [weak self] _ in
            self?.isMenuTracking = true
            self?.idleTimer?.invalidate()
        }
        menuEndObserver = NotificationCenter.default.addObserver(
            forName: NSMenu.didEndTrackingNotification, object: nil, queue: .main
        ) { [weak self] _ in
            self?.isMenuTracking = false
            self?.poke()
        }
    }
    required init(coder: NSCoder) { fatalError() }

    deinit {
        cursorHideTimer?.invalidate()
        mouseHoldTimer?.invalidate()
        idleTimer?.invalidate()
        statsTimer?.invalidate()
        hudTelemetryTimer?.invalidate()
        singleClickWork?.cancel()
        rightHoldTimer?.invalidate()
        volumeSaveWork?.cancel()
        thumbnailTask?.cancel()
        thumbnailer.invalidate()
        if let o = menuBeginObserver { NotificationCenter.default.removeObserver(o) }
        if let o = menuEndObserver { NotificationCenter.default.removeObserver(o) }
    }

    override var acceptsFirstResponder: Bool { true }
    override var isFlipped: Bool { false }

    func takeFocus() {
        guard !closed else { return }
        if window?.firstResponder is NSTextView, !inspectorPanel.isHidden { return }
        window?.makeFirstResponder(self)
    }

    func setFullscreenState(_ full: Bool) {
        isFullscreen = full
        fullBtn.setSymbol(full ? "arrow.down.right.and.arrow.up.left" : "arrow.up.left.and.arrow.down.right")
        fullBtn.toolTip = full ? "退出全屏（F / Esc）" : "全屏（F）"
        floatBtn.isHidden = full
        if full { scheduleCursorHide() }
    }

    func setFloatOnTopState(_ on: Bool) {
        isFloatOnTop = on
        floatBtn.setSymbol(on ? "pin.fill" : "pin")
        floatBtn.setActive(on)
    }

    func setMiniModeState(_ on: Bool) {
        isMiniMode = on
        miniBtn.setSymbol(on ? "pip.exit" : "pip.enter")
        miniBtn.setActive(on)
        miniBtn.toolTip = on ? "还原窗口大小（⇧T）" : "迷你悬浮小窗（⇧T）"
    }

    func performMenuAction(_ action: String) {
        switch action {
        case "rewind": jump(-10)
        case "forward": jump(10)
        case "speed_down": setSpeed(speed - 0.25)
        case "speed_up": setSpeed(speed + 0.25)
        case "speed_reset": setSpeed(1.0)
        case "mute": toggleMute()
        case "cycle_sub": cycleTrack("sub")
        case "cycle_audio": cycleTrack("audio")
        case "skip_intro": skipIntroOrChapter()
        case "screenshot": takeScreenshot()
        case "shortcuts": toggleShortcutGuide()
        default: break
        }
    }

    override func viewDidMoveToWindow() { super.viewDidMoveToWindow(); matchBackingScale() }
    override func viewDidChangeBackingProperties() { super.viewDidChangeBackingProperties(); matchBackingScale() }
    func syncVideoSurface() {
        videoView.syncDrawableSize()
    }
    private func matchBackingScale() {
        videoView.syncDrawableSize()
    }


    private func restoreSavedPrefs() {
        let ud = UserDefaults.standard
        if ud.object(forKey: "cinema.volume") != nil {
            volume = max(0, min(130, ud.double(forKey: "cinema.volume")))
        }
        if ud.object(forKey: "cinema.subScale") != nil {
            subScale = max(0.6, min(1.8, ud.double(forKey: "cinema.subScale")))
        }
        if ud.object(forKey: "cinema.playbackSpeed") != nil {
            speed = max(0.25, min(3.0, ud.double(forKey: "cinema.playbackSpeed")))
        }
        if ud.object(forKey: "cinema.holdSpeed") != nil {
            holdBoostSpeed = max(1.5, min(3.5, ud.double(forKey: "cinema.holdSpeed")))
        }
        if ud.object(forKey: "cinema.skipStepSeconds") != nil {
            skipStepSeconds = max(60, min(120, ud.double(forKey: "cinema.skipStepSeconds")))
        }
        // Anime4K 按作品/剧集独立生效，启动时保持关闭，杜绝全局默认污染真人电影
        anime4k = .off
        core.applyAnime4K(.off)
        autoSkipIntro = ud.bool(forKey: "cinema.autoSkipIntro")
        if ud.object(forKey: "cinema.dmOpacity") != nil {
            danmakuView.opacityLevel = CGFloat(max(0.3, min(1.0, ud.double(forKey: "cinema.dmOpacity"))))
        }
        if ud.object(forKey: "cinema.dmArea") != nil {
            danmakuView.areaRatio = CGFloat(max(0.25, min(0.85, ud.double(forKey: "cinema.dmArea"))))
        }
        if ud.object(forKey: "cinema.dmFontScale") != nil {
            danmakuView.fontScale = CGFloat(max(0.75, min(1.4, ud.double(forKey: "cinema.dmFontScale"))))
        }
        if ud.object(forKey: "cinema.dmScrollSpeed") != nil {
            danmakuView.scrollSpeedScale = max(0.7, min(1.5, ud.double(forKey: "cinema.dmScrollSpeed")))
        }
        if ud.object(forKey: "cinema.dmDensity") != nil,
           let d = CinemaDanmakuDensity(rawValue: ud.integer(forKey: "cinema.dmDensity")) {
            danmakuView.density = d
        }
        danmakuView.showScroll = ud.object(forKey: "cinema.dmShowScroll") == nil ? true : ud.bool(forKey: "cinema.dmShowScroll")
        let legacyHideFixed = ud.bool(forKey: "cinema.dmHideFixed")
        danmakuView.showTop = ud.object(forKey: "cinema.dmShowTop") == nil ? !legacyHideFixed : ud.bool(forKey: "cinema.dmShowTop")
        // 默认关闭底端弹幕，避免压住中文字幕
        danmakuView.showBottom = ud.object(forKey: "cinema.dmShowBottom") == nil ? false : ud.bool(forKey: "cinema.dmShowBottom")
        danmakuView.allowColor = ud.object(forKey: "cinema.dmAllowColor") == nil ? true : ud.bool(forKey: "cinema.dmAllowColor")
        danmakuView.convertToSimplified = ud.bool(forKey: "cinema.dmToSimplified")
        danmakuView.subtitleScale = subScale
        if let savedRules = ud.stringArray(forKey: "cinema.dmBlockRules") {
            danmakuView.blockRules = savedRules
        }
        core.set("volume", String(format: "%.0f", volume))
        core.set("sub-scale", String(format: "%.2f", subScale))
        core.set("speed", String(format: "%.2f", speed))
        danmakuView.setPlaybackSpeed(speed)
        speedBtn.setLabel(speed == 1.0 ? "1×" : String(format: "%.2g×", speed))
        speedBtn.setActive(abs(speed - 1.0) > 0.01)
        volumeBar.fraction = min(1, volume / 130.0)
    }

    private func buildUI() {
        addSubview(videoView)

        // 起播模糊剧照过渡层（首帧到达前托底，0.22s 柔和淡出，杜绝起播与切集黑屏）
        backdropWrap.wantsLayer = true
        backdropWrap.layer?.masksToBounds = true
        backdropWrap.translatesAutoresizingMaskIntoConstraints = false
        backdropImage.imageScaling = .scaleProportionallyUpOrDown
        backdropImage.wantsLayer = true
        backdropImage.translatesAutoresizingMaskIntoConstraints = false
        backdropImage.setContentCompressionResistancePriority(.init(1), for: .horizontal)
        backdropImage.setContentCompressionResistancePriority(.init(1), for: .vertical)
        backdropImage.setContentHuggingPriority(.init(1), for: .horizontal)
        backdropImage.setContentHuggingPriority(.init(1), for: .vertical)
        let backdropBlur = NSVisualEffectView()
        backdropBlur.material = .hudWindow
        backdropBlur.blendingMode = .withinWindow
        backdropBlur.state = .active
        backdropBlur.appearance = NSAppearance(named: .darkAqua)
        backdropBlur.alphaValue = 0.52
        backdropBlur.translatesAutoresizingMaskIntoConstraints = false
        let backdropDim = NSView()
        backdropDim.wantsLayer = true
        backdropDim.layer?.backgroundColor = NSColor(srgbRed: 0.06, green: 0.056, blue: 0.052, alpha: 0.42).cgColor
        backdropDim.translatesAutoresizingMaskIntoConstraints = false
        backdropWrap.addSubview(backdropImage)
        backdropWrap.addSubview(backdropBlur)
        backdropWrap.addSubview(backdropDim)
        NSLayoutConstraint.activate([
            backdropBlur.leadingAnchor.constraint(equalTo: backdropWrap.leadingAnchor),
            backdropBlur.trailingAnchor.constraint(equalTo: backdropWrap.trailingAnchor),
            backdropBlur.topAnchor.constraint(equalTo: backdropWrap.topAnchor),
            backdropBlur.bottomAnchor.constraint(equalTo: backdropWrap.bottomAnchor),
        ])
        addSubview(backdropWrap)

        addSubview(danmakuView)

        chrome.translatesAutoresizingMaskIntoConstraints = false
        addSubview(chrome)

        // 仅顶部留一道轻柔暗晕托住白字，不压闷画面
        let topShade = NSView()
        topShade.wantsLayer = true
        let grad = CAGradientLayer()
        grad.colors = [NSColor(white: 0, alpha: 0.42).cgColor, NSColor(white: 0, alpha: 0).cgColor]
        grad.startPoint = CGPoint(x: 0.5, y: 1)
        grad.endPoint = CGPoint(x: 0.5, y: 0)
        topShade.layer = grad
        topShade.translatesAutoresizingMaskIntoConstraints = false
        chrome.addSubview(topShade)

        let backBtn = IconButton(symbol: "chevron.left", tip: "返回（Esc）", size: 36, symbolPt: 16.5)
        backBtn.onPress = { [weak self] in self?.close() }

        let shadow = NSShadow()
        shadow.shadowColor = NSColor(white: 0, alpha: 0.55)
        shadow.shadowOffset = NSSize(width: 0, height: -1)
        shadow.shadowBlurRadius = 6

        seriesLabel.font = .systemFont(ofSize: 12, weight: .medium)
        seriesLabel.textColor = NSColor.white.withAlphaComponent(0.62)
        seriesLabel.lineBreakMode = .byTruncatingTail
        seriesLabel.shadow = shadow

        titleLabel.font = .systemFont(ofSize: 15.5, weight: .semibold)
        titleLabel.textColor = .white
        titleLabel.lineBreakMode = .byTruncatingTail
        titleLabel.shadow = shadow
        titleLabel.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)

        let titleCol = NSStackView(views: [seriesLabel, titleLabel])
        titleCol.orientation = .vertical
        titleCol.alignment = .leading
        titleCol.spacing = 1

        episodesTopBtn.onPress = { [weak self] in self?.openPanel(.episodes) }
        miniBtn.onPress = { [weak self] in self?.onToggleMiniMode?() }
        floatBtn.onPress = { [weak self] in self?.onToggleFloatOnTop?() }
        panelBtn.onPress = { [weak self] in self?.toggleInspector() }

        let topSpacer = NSView()
        topSpacer.setContentHuggingPriority(.init(1), for: .horizontal)
        telemetryBtn.isHidden = true
        telemetryBtn.onPress = { [weak self] in self?.toggleStatsHUD() }
        let topBar = NSStackView(views: [backBtn, titleCol, topSpacer, telemetryBtn, episodesTopBtn, miniBtn, floatBtn, panelBtn])
        topBar.spacing = 8
        topBar.alignment = .centerY
        topBar.translatesAutoresizingMaskIntoConstraints = false
        chrome.addSubview(topBar)

        // 底部悬浮真毛玻璃胶囊栏（两行：上行进度与两端时间，下行左/中/右三组清爽控制）
        elapsedLabel.font = .monospacedDigitSystemFont(ofSize: 11.5, weight: .medium)
        elapsedLabel.textColor = NSColor.white.withAlphaComponent(0.72)
        elapsedLabel.setContentHuggingPriority(.required, for: .horizontal)

        remainBtn.isBordered = false
        remainBtn.refusesFirstResponder = true
        remainBtn.font = .monospacedDigitSystemFont(ofSize: 11.5, weight: .medium)
        remainBtn.contentTintColor = NSColor.white.withAlphaComponent(0.72)
        remainBtn.toolTip = "点击切换总时长与剩余结束时刻"
        remainBtn.target = self
        remainBtn.action = #selector(toggleTimeMode)
        remainBtn.setContentHuggingPriority(.required, for: .horizontal)

        seekBar.translatesAutoresizingMaskIntoConstraints = false
        seekBar.onPreview = { [weak self] f in
            self?.previewFraction = f
            self?.paintTime(throttleReport: true, forceText: true)
            self?.poke()
        }
        seekBar.onSeekHint = { [weak self] seconds in
            guard let self else { return }
            self.seekHintTask?.cancel()
            guard let seconds, let reader = self.core.stream.current else { return }
            self.seekHintTask = Task { [weak self, weak reader] in
                try? await Task.sleep(for: .milliseconds(400))
                guard !Task.isCancelled, let self, !self.closed, let reader,
                      self.core.stream.current === reader,
                      seconds > max(self.pos, self.core.double("demuxer-cache-time") ?? self.pos) + 5 else { return }
                reader.predict(seconds)
            }
        }
        seekBar.onThumbnailRequest = { [weak self] seconds in
            guard let self else { return }
            self.thumbnailTask?.cancel()
            guard let seconds, !self.closed else { return }
            let bucket = CinemaThumbnailer.bucketKey(for: seconds)
            if let cached = self.thumbnailer.cachedThumbnail(at: seconds) {
                self.seekBar.setPreviewThumbnail(cached, forBucket: bucket)
                return
            }
            self.thumbnailTask = Task { [weak self] in
                try? await Task.sleep(for: .milliseconds(160))
                guard !Task.isCancelled, let self, !self.closed else { return }
                self.thumbnailer.requestThumbnail(at: seconds) { [weak self] b, img in
                    guard let self, !self.closed else { return }
                    self.seekBar.setPreviewThumbnail(img, forBucket: b)
                }
            }
        }
        seekBar.onSeek = { [weak self] f in
            guard let self, self.dur > 0 else { return }
            self.seekAbsolute(f * self.dur)
        }
        seekBar.onChapterSnap = { [weak self] idx in
            self?.jumpToChapter(index: idx)
        }
        let seekRow = NSStackView(views: [elapsedLabel, seekBar, remainBtn])
        seekRow.spacing = 10
        seekRow.alignment = .centerY

        muteBtn.onPress = { [weak self] in self?.toggleMute() }
        volumeBar.onChange = { [weak self] f in self?.setVolume(f * 130.0, showHUD: false) }
        speedBtn.onPress = { [weak self] in
            guard let self else { return }
            if abs(self.speed - 1.0) > 0.01 {
                self.setSpeed(1.0)
            } else {
                self.openPanel(.picture)
            }
        }
        prevBtn.onPress = { [weak self] in self?.askPrev() }
        rewindBtn.onPress = { [weak self] in self?.jump(-10) }
        playBtn.onPress = { [weak self] in self?.togglePause() }
        forwardBtn.onPress = { [weak self] in self?.jump(10) }
        nextBtn.onPress = { [weak self] in self?.askNext() }
        askBtn.onPress = { [weak self] in self?.askNijikaCurrentLine() }
        subBtn.onPress = { [weak self] in self?.openPanel(.subtitles) }
        danmakuBtn.onPress = { [weak self] in self?.toggleDanmaku() }
        fullBtn.onPress = { [weak self] in self?.onToggleFullscreen?() }

        let leftGroup = NSStackView(views: [muteBtn, volumeBar, speedBtn])
        leftGroup.spacing = 6
        leftGroup.alignment = .centerY

        let centerGroup = NSStackView(views: [prevBtn, rewindBtn, playBtn, forwardBtn, nextBtn])
        centerGroup.spacing = 8
        centerGroup.alignment = .centerY

        let rightGroup = NSStackView(views: [askBtn, subBtn, danmakuBtn, fullBtn])
        rightGroup.spacing = 6
        rightGroup.alignment = .centerY

        let ctrlBar = NSView()
        ctrlBar.translatesAutoresizingMaskIntoConstraints = false
        leftGroup.translatesAutoresizingMaskIntoConstraints = false
        centerGroup.translatesAutoresizingMaskIntoConstraints = false
        rightGroup.translatesAutoresizingMaskIntoConstraints = false
        ctrlBar.addSubview(leftGroup)
        ctrlBar.addSubview(centerGroup)
        ctrlBar.addSubview(rightGroup)

        let dockCol = NSStackView(views: [seekRow, ctrlBar])
        dockCol.orientation = .vertical
        dockCol.spacing = 6
        dockCol.translatesAutoresizingMaskIntoConstraints = false
        bottomDock.addSubview(dockCol)
        chrome.addSubview(bottomDock)
        seekBar.attachTip(to: chrome)

        // 统计信息玻璃块
        statsLabel.font = .monospacedSystemFont(ofSize: 11.5, weight: .regular)
        statsLabel.textColor = NSColor.white.withAlphaComponent(0.92)
        statsLabel.translatesAutoresizingMaskIntoConstraints = false
        statsBox.addSubview(statsLabel)
        statsBox.isHidden = true

        // 右侧五合一面板回调（切换页签重置滚动，原地改选项保留滚位）
        inspectorPanel.onSwitchTab = { [weak self] _ in self?.rebuildInspectorBody(preserveScroll: false) }
        inspectorPanel.onClose = { [weak self] in
            self?.setInspectorHidden(true)
            self?.takeFocus()
            self?.poke()
        }

        skipIntroPill.onSkip = { [weak self] in self?.skipIntroOrChapter() }
        skipIntroPill.onCancelAutoSkip = { [weak self] in
            guard let self else { return }
            self.autoSkipCancelledThisEp = true
            self.autoSkipCountdownStart = nil
            self.hud.show("本集不自动跳过片头", symbol: "hand.raised", seconds: 1.5)
            self.checkIntroOutroState()
        }
        screenshotToast.onCopy = { [weak self] _, img in
            let pb = NSPasteboard.general
            pb.clearContents()
            pb.writeObjects([img])
            self?.screenshotToast.markCopied()
        }
        screenshotToast.onReveal = { url in
            NSWorkspace.shared.activateFileViewerSelecting([url])
        }
        screenshotToast.onOpen = { url in
            NSWorkspace.shared.open(url)
        }
        nextUpCard.onPlayNow = { [weak self] in self?.askNext() }
        nextUpCard.onCancel = { [weak self] in
            self?.outroDismissedThisEp = true
            self?.takeFocus()
            self?.poke()
        }

        // 错误恢复浮层（留在原生层内，不与网页分裂）
        errorTitle.font = .systemFont(ofSize: 14, weight: .semibold)
        errorTitle.textColor = .white
        errorTitle.alignment = .center
        let retryBtn = PillButton(title: "从当前位置重试", symbol: "arrow.clockwise", accent: true, height: 30)
        retryBtn.onPress = { [weak self] in self?.retryCurrentStream() }
        let iinaBtn = PillButton(title: "用 IINA 打开", height: 30)
        iinaBtn.onPress = { [weak self] in self?.report(["type": "handoff", "app": "iina", "pos": self?.pos ?? 0], force: true) }
        let errCloseBtn = PillButton(title: "关闭", height: 30)
        errCloseBtn.onPress = { [weak self] in self?.close() }
        [retryBtn, iinaBtn, errCloseBtn].forEach { streamActions.addArrangedSubview($0) }
        let retrySwitch = PillButton(title: "重试", symbol: "arrow.clockwise", accent: true, height: 30)
        retrySwitch.onPress = { [weak self] in self?.resolveSwitch(retry: true) }
        let stay = PillButton(title: "留在当前影片", height: 30)
        stay.onPress = { [weak self] in self?.resolveSwitch(retry: false) }
        [retrySwitch, stay].forEach { switchActions.addArrangedSubview($0) }
        switchActions.isHidden = true
        let errCol = NSStackView(views: [errorTitle, streamActions, switchActions])
        errCol.orientation = .vertical
        errCol.alignment = .centerX
        errCol.spacing = 12
        errCol.translatesAutoresizingMaskIntoConstraints = false
        errorCard.addSubview(errCol)
        errorCard.isHidden = true

        spinner.style = .spinning
        spinner.controlSize = .regular
        spinner.appearance = NSAppearance(named: .darkAqua)
        spinner.translatesAutoresizingMaskIntoConstraints = false

        bufferSpeedLabel.font = .monospacedDigitSystemFont(ofSize: 12, weight: .medium)
        bufferSpeedLabel.textColor = NSColor.white.withAlphaComponent(0.82)
        bufferSpeedLabel.alignment = .center
        bufferSpeedLabel.shadow = shadow
        bufferSpeedLabel.isHidden = true
        bufferSpeedLabel.translatesAutoresizingMaskIntoConstraints = false

        addSubview(centerPulse)
        addSubview(hud)
        addSubview(holdBadge)
        addSubview(statsBox)
        addSubview(skipIntroPill)
        addSubview(screenshotToast)
        addSubview(inspectorPanel)
        addSubview(nextUpCard)
        addSubview(errorCard)
        addSubview(spinner)
        addSubview(bufferSpeedLabel)

        let shadeH = topShade.heightAnchor.constraint(equalToConstant: 96 + topInset)
        let stackTop = topBar.topAnchor.constraint(equalTo: chrome.topAnchor, constant: topInset + 14)
        let holdTop = holdBadge.topAnchor.constraint(equalTo: topAnchor, constant: topInset + 56)
        let hudTop = hud.topAnchor.constraint(equalTo: topAnchor, constant: topInset + 56)
        let statsTop = statsBox.topAnchor.constraint(equalTo: topAnchor, constant: topInset + 72)
        let panelTop = inspectorPanel.topAnchor.constraint(equalTo: topAnchor, constant: topInset + 60)
        let skipBottom = skipIntroPill.bottomAnchor.constraint(equalTo: bottomAnchor, constant: -114)
        let skipTrail = skipIntroPill.trailingAnchor.constraint(equalTo: trailingAnchor, constant: -28)
        let nextTrail = nextUpCard.trailingAnchor.constraint(equalTo: trailingAnchor, constant: -28)
        let shotBottom = screenshotToast.bottomAnchor.constraint(equalTo: bottomAnchor, constant: -114)
        topShadeHeightConstraint = shadeH
        topStackTopConstraint = stackTop
        holdBadgeTopConstraint = holdTop
        hudTopConstraint = hudTop
        statsTopConstraint = statsTop
        panelTopConstraint = panelTop
        skipPillBottomConstraint = skipBottom
        skipPillTrailingConstraint = skipTrail
        nextUpTrailingConstraint = nextTrail
        screenshotToastBottomConstraint = shotBottom

        let dockWidth = bottomDock.widthAnchor.constraint(lessThanOrEqualToConstant: 940)
        let dockLead = bottomDock.leadingAnchor.constraint(greaterThanOrEqualTo: chrome.leadingAnchor, constant: 24)
        let dockTrail = bottomDock.trailingAnchor.constraint(lessThanOrEqualTo: chrome.trailingAnchor, constant: -24)
        let dockFill = bottomDock.widthAnchor.constraint(equalTo: chrome.widthAnchor, constant: -48)
        // A preferred full-width dock must yield before AppKit resizes its host window.
        dockFill.priority = NSLayoutConstraint.Priority(200)

        NSLayoutConstraint.activate([
            videoView.leadingAnchor.constraint(equalTo: leadingAnchor), videoView.trailingAnchor.constraint(equalTo: trailingAnchor),
            videoView.topAnchor.constraint(equalTo: topAnchor), videoView.bottomAnchor.constraint(equalTo: bottomAnchor),
            backdropWrap.leadingAnchor.constraint(equalTo: leadingAnchor), backdropWrap.trailingAnchor.constraint(equalTo: trailingAnchor),
            backdropWrap.topAnchor.constraint(equalTo: topAnchor), backdropWrap.bottomAnchor.constraint(equalTo: bottomAnchor),
            backdropImage.leadingAnchor.constraint(equalTo: backdropWrap.leadingAnchor, constant: -30),
            backdropImage.trailingAnchor.constraint(equalTo: backdropWrap.trailingAnchor, constant: 30),
            backdropImage.topAnchor.constraint(equalTo: backdropWrap.topAnchor, constant: -30),
            backdropImage.bottomAnchor.constraint(equalTo: backdropWrap.bottomAnchor, constant: 30),
            backdropDim.leadingAnchor.constraint(equalTo: backdropWrap.leadingAnchor), backdropDim.trailingAnchor.constraint(equalTo: backdropWrap.trailingAnchor),
            backdropDim.topAnchor.constraint(equalTo: backdropWrap.topAnchor), backdropDim.bottomAnchor.constraint(equalTo: backdropWrap.bottomAnchor),
            danmakuView.leadingAnchor.constraint(equalTo: leadingAnchor), danmakuView.trailingAnchor.constraint(equalTo: trailingAnchor),
            danmakuView.topAnchor.constraint(equalTo: topAnchor), danmakuView.bottomAnchor.constraint(equalTo: bottomAnchor),
            chrome.leadingAnchor.constraint(equalTo: leadingAnchor), chrome.trailingAnchor.constraint(equalTo: trailingAnchor),
            chrome.topAnchor.constraint(equalTo: topAnchor), chrome.bottomAnchor.constraint(equalTo: bottomAnchor),
            topShade.leadingAnchor.constraint(equalTo: chrome.leadingAnchor), topShade.trailingAnchor.constraint(equalTo: chrome.trailingAnchor),
            topShade.topAnchor.constraint(equalTo: chrome.topAnchor), shadeH,
            topBar.leadingAnchor.constraint(equalTo: chrome.leadingAnchor, constant: 20),
            topBar.trailingAnchor.constraint(equalTo: chrome.trailingAnchor, constant: -20),
            stackTop,
            bottomDock.centerXAnchor.constraint(equalTo: chrome.centerXAnchor),
            bottomDock.bottomAnchor.constraint(equalTo: chrome.bottomAnchor, constant: -18),
            dockWidth, dockLead, dockTrail, dockFill,
            dockCol.leadingAnchor.constraint(equalTo: bottomDock.leadingAnchor, constant: 18),
            dockCol.trailingAnchor.constraint(equalTo: bottomDock.trailingAnchor, constant: -18),
            dockCol.topAnchor.constraint(equalTo: bottomDock.topAnchor, constant: 11),
            dockCol.bottomAnchor.constraint(equalTo: bottomDock.bottomAnchor, constant: -11),
            seekRow.widthAnchor.constraint(equalTo: dockCol.widthAnchor),
            seekBar.heightAnchor.constraint(equalToConstant: 24),
            ctrlBar.widthAnchor.constraint(equalTo: dockCol.widthAnchor),
            ctrlBar.heightAnchor.constraint(equalToConstant: 42),
            leftGroup.leadingAnchor.constraint(equalTo: ctrlBar.leadingAnchor),
            leftGroup.centerYAnchor.constraint(equalTo: ctrlBar.centerYAnchor),
            centerGroup.centerXAnchor.constraint(equalTo: ctrlBar.centerXAnchor),
            centerGroup.centerYAnchor.constraint(equalTo: ctrlBar.centerYAnchor),
            rightGroup.trailingAnchor.constraint(equalTo: ctrlBar.trailingAnchor),
            rightGroup.centerYAnchor.constraint(equalTo: ctrlBar.centerYAnchor),
            centerPulse.centerXAnchor.constraint(equalTo: centerXAnchor),
            centerPulse.centerYAnchor.constraint(equalTo: centerYAnchor),
            hud.centerXAnchor.constraint(equalTo: centerXAnchor), hudTop,
            holdBadge.centerXAnchor.constraint(equalTo: centerXAnchor), holdTop,
            statsBox.leadingAnchor.constraint(equalTo: leadingAnchor, constant: 24), statsTop,
            statsLabel.leadingAnchor.constraint(equalTo: statsBox.leadingAnchor, constant: 14),
            statsLabel.trailingAnchor.constraint(equalTo: statsBox.trailingAnchor, constant: -14),
            statsLabel.topAnchor.constraint(equalTo: statsBox.topAnchor, constant: 10),
            statsLabel.bottomAnchor.constraint(equalTo: statsBox.bottomAnchor, constant: -10),
            statsBox.widthAnchor.constraint(lessThanOrEqualToConstant: 420),
            skipTrail,
            skipBottom,
            screenshotToast.leadingAnchor.constraint(equalTo: leadingAnchor, constant: 24),
            shotBottom,
            inspectorPanel.trailingAnchor.constraint(equalTo: trailingAnchor, constant: -20),
            panelTop,
            inspectorPanel.bottomAnchor.constraint(equalTo: bottomAnchor, constant: -112),
            inspectorPanel.widthAnchor.constraint(equalToConstant: 352),
            nextTrail,
            {
                let c = nextUpCard.bottomAnchor.constraint(equalTo: bottomAnchor, constant: -114)
                nextUpBottomConstraint = c
                return c
            }(),
            errorCard.centerXAnchor.constraint(equalTo: centerXAnchor),
            errorCard.centerYAnchor.constraint(equalTo: centerYAnchor),
            errCol.leadingAnchor.constraint(equalTo: errorCard.leadingAnchor, constant: 22),
            errCol.trailingAnchor.constraint(equalTo: errorCard.trailingAnchor, constant: -22),
            errCol.topAnchor.constraint(equalTo: errorCard.topAnchor, constant: 18),
            errCol.bottomAnchor.constraint(equalTo: errorCard.bottomAnchor, constant: -18),
            errorCard.widthAnchor.constraint(lessThanOrEqualToConstant: 440),
            spinner.centerXAnchor.constraint(equalTo: centerXAnchor), spinner.centerYAnchor.constraint(equalTo: centerYAnchor),
            bufferSpeedLabel.centerXAnchor.constraint(equalTo: centerXAnchor),
            bufferSpeedLabel.topAnchor.constraint(equalTo: spinner.bottomAnchor, constant: 10),
        ])
    }


    // MARK: 播放与生命周期

    func play(_ req: CinemaRequest) {
        cancelHoldSpeed()
        guard !closed else { return }
        preferences.flush()
        switchAttempt = nil
        request = req
        fileLoaded = false
        ended = false
        autoSkippedThisEp = false
        autoSkipCancelledThisEp = false
        autoSkipCountdownStart = nil
        outroCardShownThisEp = false
        outroEDCardShownThisEp = false
        outroDismissedThisEp = false
        retryBudget.beginSession(itemID: req.id)
        lastProgressPos = req.start
        abState = 0
        abPointA = nil
        abPointB = nil
        seekBar.abLoopRange = nil
        seekBar.clearPreviewThumbnail()
        thumbnailTask?.cancel()
        thumbnailer.setMainPlayerReady(false)
        thumbnailer.prepare(url: req.url, httpHeaderFields: req.httpHeaderFields)
        pos = req.start; dur = 0; lastPaintedSec = -1
        seekBar.fraction = 0; seekBar.buffered = 0; seekBar.duration = 0
        seekBar.danmakuDensity = []
        seekBar.hideTip()
        if let intro = req.intro, let end = intro.end, end > intro.start {
            seekBar.introRange = (intro.start, end)
        } else {
            seekBar.introRange = nil
        }
        hud.hide()
        skipIntroPill.hidePill()
        screenshotToast.hideNow()
        errorCard.isHidden = true
        nextUpCard.cancel()
        setInspectorHidden(true)
        inspectorPanel.setEpisodesVisible(req.episodes.count > 1)
        inspectorPanel.setChaptersVisible(req.chapters.count > 1)

        // 切集彻底清空旧弹幕与旧字幕搜索结果，并重置缓冲冻结态，杜绝串集或错误后卡死
        danmakuView.clearAllData()
        danmakuView.setBuffering(false)
        dmLoadingForId = ""
        dmLoadedItemId = ""
        dmMatchedTitle = ""; dmEpisodeTitle = ""; dmSourceKey = ""; dmTotalCount = 0; dmLastError = ""
        dmCandidates = []
        dmBrowseQuery = ""
        subSearching = false; subDownloading = false; subSearchItems = []; subSearchError = ""

        // 应用服务端同步来的本剧偏好（偏移、超分、弹幕默认开关）；无超分配置时显式清空着色器杜绝跨片粘连
        danmakuView.timeOffset = req.seriesPrefs.dmOffset
        let localSeriesA4K = req.seriesId.isEmpty
            ? nil
            : UserDefaults.standard.string(forKey: "cinema.series.\(req.seriesId).anime4k")
        let resolvedA4K = CinemaPlaybackPolicy.resolvedAnime4KPreset(
            seriesPrefRaw: req.seriesPrefs.anime4k,
            localSeriesFallback: localSeriesA4K
        )
        anime4k = resolvedA4K
        core.applyAnime4K(resolvedA4K)
        let savedDmOn = req.seriesPrefs.dmOn ?? UserDefaults.standard.bool(forKey: "cinema.dmDefaultOn")
        danmakuView.enabled = savedDmOn
        danmakuBtn.setActive(savedDmOn)
        if savedDmOn {
            requestDanmakuLoad(query: nil, sourceKey: nil, silent: true)
        }

        // 顶部两行标题（剧名小灰、单集名半粗）
        let sName = req.seriesName.trimmingCharacters(in: .whitespacesAndNewlines)
        if !sName.isEmpty && req.title != sName {
            seriesLabel.stringValue = sName
            seriesLabel.isHidden = false
            let cleaned = req.title.hasPrefix(sName) ? String(req.title.dropFirst(sName.count)).trimmingCharacters(in: .whitespaces) : req.title
            titleLabel.stringValue = cleaned.isEmpty ? req.title : cleaned
        } else {
            seriesLabel.stringValue = ""
            seriesLabel.isHidden = true
            titleLabel.stringValue = req.title
        }

        prevBtn.isHidden = !req.hasPrev
        nextBtn.isHidden = !req.hasNext
        episodesTopBtn.isHidden = req.episodes.count <= 1
        seekBar.chapters = req.chapters.map { ($0.name, $0.start) }

        // 起播剧照垫底（模糊+柔暗），视频首帧就绪后再交叉淡出；切集时清空残余动画与旧图防串封面
        backdropWrap.layer?.removeAllAnimations()
        if !req.backdrop.isEmpty, let u = CinemaImageBridge.shared.url(req.backdrop) {
            backdropWrap.alphaValue = 1
            backdropWrap.isHidden = false
            backdropImage.sd_setImage(with: u, placeholderImage: nil, options: [.handleCookies, .retryFailed]) { [weak self] _, _, _, _ in
                self?.updateNowPlaying()
            }
        } else {
            backdropImage.sd_cancelCurrentImageLoad()
            backdropImage.image = nil
            backdropWrap.isHidden = true
        }
        spinner.startAnimation(nil)
        spinner.isHidden = false
        bufferSpeedLabel.stringValue = "连接片源…"
        bufferSpeedLabel.isHidden = false

        subDir.map { try? FileManager.default.removeItem(at: $0) }
        subDir = FileManager.default.temporaryDirectory.appendingPathComponent("hakoniwa-subs-\(UUID().uuidString)")
        try? FileManager.default.createDirectory(at: subDir!, withIntermediateDirectories: true)

        let alang = CinemaPlaybackPolicy.mpvAudioLangPriority(for: req.originalLanguage)
        core.set("alang", alang)
        core.set("aid", "auto")
        core.set("start", req.start > 1 ? "+\(Int(req.start))" : "none")
        core.set("pause", "no")
        core.set("ab-loop-a", "no")
        core.set("ab-loop-b", "no")
        if let headers = req.httpHeaderFields, !headers.isEmpty {
            core.set("http-header-fields", headers)
            core.command(["loadfile", req.url, "replace"])
        } else {
            core.set("http-header-fields", "")
            core.command(["loadfile", core.stream.path(req.url), "replace"])
        }
        if req.start > 1 { hud.show("续播 \(cinemaFmtTime(req.start))", symbol: "play.fill", seconds: 2.2) }
        setSleepPrevention(true)
        setupRemoteMediaCommands()
        updateNowPlaying()
        paintTime(throttleReport: true, forceText: true)
        poke()
        scheduleCursorHide()
        takeFocus()
    }

    func deliverInitialSubtitles(_ subs: [CinemaSubtitlePayload], sessionId: Int, itemId: String) {
        guard let req = request, req.sessionId == sessionId, req.id == itemId, !subs.isEmpty else { return }
        request?.subtitles = subs
        if dur > 0 {
            mountExternalSubtitles(subs)
        }
    }

    private func mountExternalSubtitles(_ subs: [CinemaSubtitlePayload]) {
        guard let dir = subDir, !subs.isEmpty else { return }
        let existingExternal = Set(core.tracks("sub").filter(\.external).map(\.label))
        for (i, s) in subs.enumerated() where !existingExternal.contains(s.label) {
            let ext = ["ass", "ssa", "srt", "vtt"].contains(s.ext) ? s.ext : "srt"
            let file = dir.appendingPathComponent("init-\(i).\(ext)")
            guard (try? s.text.write(to: file, atomically: true, encoding: .utf8)) != nil else { continue }
            let hasZh = core.tracks("sub").contains {
                CinemaPlaybackPolicy.isChineseSubtitleTrack(lang: $0.lang, label: $0.label)
            }
            core.command(["sub-add", file.path, i == 0 && !hasZh ? "select" : "auto", s.label, s.lang])
        }
        applySeriesTrackPrefs()
    }

    func switchFailed(session: Int, attempt: Int, version: Bool, detail: String? = nil) {
        guard !closed, sessionId == session else { return }
        switchAttempt = attempt
        spinner.stopAnimation(nil)
        spinner.isHidden = true
        bufferSpeedLabel.isHidden = true
        let base = version ? "暂时无法切换片源" : "暂时无法打开这一集"
        if let detail, !detail.isEmpty {
            errorTitle.stringValue = "\(base)（\(detail)）"
        } else {
            errorTitle.stringValue = base
        }
        streamActions.isHidden = true
        switchActions.isHidden = false
        errorCard.isHidden = false
        takeFocus()
        poke()
    }

    private func resolveSwitch(retry: Bool) {
        guard let attempt = switchAttempt else { return }
        switchAttempt = nil
        errorCard.isHidden = true
        report(["type": retry ? "retry_switch" : "stay", "attempt": attempt])
        takeFocus()
        poke()
    }

    private func retryCurrentStream() {
        guard let req = request else { return }
        errorCard.isHidden = true
        spinner.isHidden = false
        spinner.startAnimation(nil)
        bufferSpeedLabel.stringValue = "重连中…"
        bufferSpeedLabel.isHidden = false
        let resumePos = pos > 2 ? pos : req.start
        // 走专门的 fresh_stream_retry（重新取最新直链并从当前断点无损恢复），不误走 switch_version 污染版本偏好
        report(["type": "fresh_stream_retry", "pos": resumePos], force: true)
    }

    private func setSleepPrevention(_ active: Bool) {
        if active {
            guard sleepActivity == nil else { return }
            sleepActivity = ProcessInfo.processInfo.beginActivity(
                options: [.idleDisplaySleepDisabled, .idleSystemSleepDisabled, .userInitiated],
                reason: "箱庭影厅正在播放视频"
            )
        } else if let act = sleepActivity {
            ProcessInfo.processInfo.endActivity(act)
            sleepActivity = nil
        }
    }

    private func setupRemoteMediaCommands() {
        guard mediaCommandTokens.isEmpty else { return }
        let rc = MPRemoteCommandCenter.shared()
        func reg(_ cmd: MPRemoteCommand, _ block: @escaping (MPRemoteCommandEvent) -> MPRemoteCommandHandlerStatus) {
            cmd.isEnabled = true
            let tok = cmd.addTarget(handler: block)
            mediaCommandTokens.append((cmd, tok))
        }
        reg(rc.playCommand) { [weak self] _ in self?.setPaused(false); return .success }
        reg(rc.pauseCommand) { [weak self] _ in self?.setPaused(true); return .success }
        reg(rc.togglePlayPauseCommand) { [weak self] _ in self?.togglePause(); return .success }
        reg(rc.nextTrackCommand) { [weak self] _ in
            guard let self, self.request?.hasNext == true else { return .commandFailed }
            self.askNext(); return .success
        }
        reg(rc.previousTrackCommand) { [weak self] _ in
            guard let self, self.request?.hasPrev == true else { return .commandFailed }
            self.askPrev(); return .success
        }
        rc.skipForwardCommand.preferredIntervals = [10]
        reg(rc.skipForwardCommand) { [weak self] ev in
            let interval = (ev as? MPSkipIntervalCommandEvent)?.interval ?? 10
            self?.jump(interval); return .success
        }
        rc.skipBackwardCommand.preferredIntervals = [10]
        reg(rc.skipBackwardCommand) { [weak self] ev in
            let interval = (ev as? MPSkipIntervalCommandEvent)?.interval ?? 10
            self?.jump(-interval); return .success
        }
        reg(rc.changePlaybackPositionCommand) { [weak self] ev in
            guard let ev = ev as? MPChangePlaybackPositionCommandEvent else { return .commandFailed }
            self?.seekAbsolute(ev.positionTime); return .success
        }
        rc.nextTrackCommand.isEnabled = request?.hasNext == true
        rc.previousTrackCommand.isEnabled = request?.hasPrev == true
    }

    private func teardownRemoteMediaCommands() {
        guard !mediaCommandTokens.isEmpty else { return }
        for (cmd, tok) in mediaCommandTokens {
            cmd.removeTarget(tok)
            cmd.isEnabled = false
        }
        mediaCommandTokens.removeAll()
        MPNowPlayingInfoCenter.default().nowPlayingInfo = nil
        MPNowPlayingInfoCenter.default().playbackState = .stopped
    }

    private func updateNowPlaying() {
        guard let req = request, !closed else { return }
        let rc = MPRemoteCommandCenter.shared()
        rc.nextTrackCommand.isEnabled = req.hasNext
        rc.previousTrackCommand.isEnabled = req.hasPrev
        var info: [String: Any] = [
            MPMediaItemPropertyTitle: req.title,
            MPNowPlayingInfoPropertyElapsedPlaybackTime: pos,
            MPNowPlayingInfoPropertyPlaybackRate: paused ? 0.0 : speed,
        ]
        if !req.seriesName.isEmpty { info[MPMediaItemPropertyArtist] = req.seriesName }
        if dur > 0 { info[MPMediaItemPropertyPlaybackDuration] = dur }
        if let img = backdropImage.image {
            info[MPMediaItemPropertyArtwork] = MPMediaItemArtwork(boundsSize: img.size) { _ in img }
        }
        MPNowPlayingInfoCenter.default().nowPlayingInfo = info
        MPNowPlayingInfoCenter.default().playbackState = paused ? .paused : .playing
    }

    // MARK: mpv 事件与动态 HDR

    private func syncChapters() {
        let mpvCh = core.chapters()
        if !mpvCh.isEmpty {
            seekBar.chapters = mpvCh.map { ($0.title, $0.time) }
        } else if let req = request, !req.chapters.isEmpty {
            seekBar.chapters = req.chapters.map { ($0.name, $0.start) }
        } else {
            seekBar.chapters = []
        }
        inspectorPanel.setChaptersVisible(seekBar.chapters.count > 1)
        tryDetectIntroFromChapters()
    }

    /// 来源优先级：manual/learned(100) > emby/server(40) > chapter(30) > danmaku(20)
    private static func introSourcePriority(_ source: String) -> Int {
        switch source.lowercased() {
        case "learned", "manual": return 100
        case "chapter": return 30
        case "danmaku": return 20
        case "": return 40
        default: return 40
        }
    }

    private func mergeIntroCandidate(_ candidate: CinemaIntroRange) {
        let newPrio = Self.introSourcePriority(candidate.source)
        if let cur = request?.intro {
            let curPrio = Self.introSourcePriority(cur.source)
            // 如果当前已有更高优先级且完整的片头，仅在缺 outro 时补充 outro
            if cur.end != nil && curPrio >= newPrio {
                if cur.outro == nil, let out = candidate.outro {
                    var updated = cur
                    updated.outro = out
                    request?.intro = updated
                }
                return
            }
            var merged = candidate
            if merged.outro == nil { merged.outro = cur.outro }
            request?.intro = merged
        } else {
            request?.intro = candidate
        }
        if let intro = request?.intro, let end = intro.end, end > intro.start {
            seekBar.introRange = (intro.start, end)
        }
    }

    private func tryDetectIntroFromChapters() {
        guard dur > 300, seekBar.chapters.count >= 2 else { return }
        if let detected = CinemaChapterOpEdDetector.detect(chapters: seekBar.chapters, duration: dur) {
            mergeIntroCandidate(detected)
        }
    }

    private func refreshDanmakuHeatmap() {
        if danmakuView.enabled && dur > 10 && !danmakuView.rawItems.isEmpty {
            seekBar.danmakuDensity = danmakuView.densityBuckets(duration: dur)
        } else {
            seekBar.danmakuDensity = []
        }
    }

    private func fadeOutBackdrop() {
        guard !backdropWrap.isHidden else { return }
        let d = NSWorkspace.shared.accessibilityDisplayShouldReduceMotion ? 0 : 0.22
        NSAnimationContext.runAnimationGroup({ $0.duration = d; backdropWrap.animator().alphaValue = 0 }, completionHandler: { [weak self] in
            if self?.backdropWrap.alphaValue == 0 { self?.backdropWrap.isHidden = true }
        })
    }

    // Retry once outside the range reader. Do not re-enter play(), which
    // resets the retry budget and creates a fresh watch on every failure.
    private func fallbackToDirect() -> Bool {
        guard !closed, core.stream.current != nil, let req = request, retryBudget.consumeDirectFallback() else { return false }
        let resume = pos > 2 ? pos : req.start
        core.set("start", resume > 0 ? String(format: "%.2f", resume) : "none")
        core.command(["loadfile", core.stream.path(req.url, direct: true), "replace"])
        return true
    }

    private func handleStreamFailure(detail: String) {
        let decision = CinemaPlaybackPolicy.decideEndFileError(
            canFallbackDirect: !retryBudget.usedDirectFallback && core.stream.current != nil && request != nil,
            canRenewFreshStream: !retryBudget.usedFreshRenewal && request != nil
        )
        switch decision {
        case .fallbackDirect:
            if fallbackToDirect() { return }
        case .renewFreshStream:
            if retryBudget.consumeFreshRenewal() {
                hud.show("播放链接已续期，正在无缝重连…", symbol: "arrow.triangle.2.circlepath", seconds: 2.2)
                report(["type": "fresh_stream_retry", "pos": max(0, pos)], force: true)
                return
            }
        case .showStreamError, .markCompleted:
            break
        }
        setSleepPrevention(false)
        danmakuView.setBuffering(true)
        spinner.stopAnimation(nil); spinner.isHidden = true
        bufferSpeedLabel.isHidden = true
        switchAttempt = nil
        switchActions.isHidden = true
        streamActions.isHidden = false
        errorTitle.stringValue = "当前片源暂时无法播放（\(detail)）"
        errorCard.isHidden = false
        poke()
    }

    private func handle(_ ev: UnsafePointer<mpv_event>) {
        switch ev.pointee.event_id {
        case MPV_EVENT_SEEK:
            core.stream.current?.seekStarted()
        case MPV_EVENT_FILE_LOADED:
            fileLoaded = true
            thumbnailer.setMainPlayerReady(true)
            danmakuView.setBuffering(false)
            spinner.stopAnimation(nil); spinner.isHidden = true
            bufferSpeedLabel.stringValue = ""
            bufferSpeedLabel.isHidden = true
            errorCard.isHidden = true
            fadeOutBackdrop()
            if let subs = request?.subtitles, !subs.isEmpty { mountExternalSubtitles(subs) }
            else { applySeriesTrackPrefs() }
            syncChapters()
            updateSubButtonActive()
            updateNowPlaying()
            // 读取视频真实显示尺寸通知窗口锁定宽高比（对标 IINA 窗口零黑边手感）
            if let dw = core.double("video-params/dw"), let dh = core.double("video-params/dh"), dw > 64, dh > 64 {
                onVideoSizeChanged?(NSSize(width: dw, height: dh))
            } else if let w = core.double("dwidth"), let h = core.double("dheight"), w > 64, h > 64 {
                onVideoSizeChanged?(NSSize(width: w, height: h))
            }
            if !inspectorPanel.isHidden { rebuildInspectorBody() }
        case MPV_EVENT_END_FILE:
            let data = ev.pointee.data?.assumingMemoryBound(to: mpv_event_end_file.self).pointee
            if data?.reason == MPV_END_FILE_REASON_ERROR {
                let msg = String(cString: mpv_error_string(data?.error ?? 0))
                handleStreamFailure(detail: msg)
            }
        case MPV_EVENT_PROPERTY_CHANGE:
            let p = ev.pointee.data.assumingMemoryBound(to: mpv_event_property.self).pointee
            let name = String(cString: p.name)
            switch name {
            case "time-pos":
                if p.format == MPV_FORMAT_DOUBLE {
                    let nextPos = p.data.load(as: Double.self)
                    let dt = nextPos - lastProgressPos
                    if !paused && dt > 0 && dt < 3 {
                        retryBudget.markPlaybackProgress(deltaSeconds: dt)
                    }
                    lastProgressPos = nextPos
                    pos = nextPos
                    danmakuView.tick(time: pos, speed: speed)
                    checkIntroOutroState()
                }
            case "duration":
                if p.format == MPV_FORMAT_DOUBLE {
                    dur = p.data.load(as: Double.self)
                    seekBar.duration = dur
                    tryDetectIntroFromChapters()
                    refreshDanmakuHeatmap()
                    updateNowPlaying()
                    paintTime(throttleReport: true, forceText: true)
                }
            case "chapter-list/count":
                syncChapters()
            case "video-params/gamma":
                if p.format == MPV_FORMAT_STRING, let c = p.data.assumingMemoryBound(to: UnsafePointer<CChar>?.self).pointee {
                    currentGamma = String(cString: c)
                    refreshScreenEDR()
                }
            case "video-params/sig-peak":
                if p.format == MPV_FORMAT_DOUBLE {
                    currentSigPeak = p.data.load(as: Double.self)
                    refreshScreenEDR()
                }
            case "pause":
                if p.format == MPV_FORMAT_FLAG {
                    paused = p.data.load(as: Int32.self) != 0
                    danmakuView.setPaused(paused)
                    // keep-open=yes 在播到 EOF 时会自动置 pause=yes，此时绝不能把刚弹出的下一集倒计时冻死
                    if !ended {
                        nextUpCard.setPaused(paused)
                    }
                    playBtn.setSymbol(paused ? "play.fill" : "pause.fill")
                    setSleepPrevention(!paused)
                    updateNowPlaying()
                    poke()
                    if !paused { scheduleCursorHide() }
                    report(timeEvent(), force: true)
                }
            case "mute":
                if p.format == MPV_FORMAT_FLAG {
                    muted = p.data.load(as: Int32.self) != 0
                    paintVolumeIcon()
                }
            case "volume":
                if p.format == MPV_FORMAT_DOUBLE {
                    volume = p.data.load(as: Double.self)
                    volumeBar.fraction = min(1, volume / 130.0)
                    paintVolumeIcon()
                }
            case "speed":
                if p.format == MPV_FORMAT_DOUBLE {
                    let reported = p.data.load(as: Double.self)
                    // 长按倍速期间不覆写用户常驻基准倍速与按钮显示
                    if rightHoldFired || mouseHoldFired { break }
                    speed = reported
                    danmakuView.setPlaybackSpeed(speed)
                    speedBtn.setLabel(speed == 1.0 ? "1×" : String(format: "%.2g×", speed))
                    speedBtn.setActive(abs(speed - 1.0) > 0.01)
                    updateNowPlaying()
                }
            case "paused-for-cache":
                if p.format == MPV_FORMAT_FLAG {
                    let waiting = p.data.load(as: Int32.self) != 0
                    // 起播文件尚未加载完成前忽略初始 paused-for-cache=0，避免提前关掉「连接片源…」加载圈
                    guard fileLoaded || waiting else { break }
                    danmakuView.setBuffering(waiting)
                    spinner.isHidden = !waiting
                    bufferSpeedLabel.isHidden = !waiting
                    if waiting {
                        spinner.startAnimation(nil)
                        if bufferSpeedLabel.stringValue.isEmpty { bufferSpeedLabel.stringValue = "缓冲中…" }
                    } else {
                        spinner.stopAnimation(nil)
                        bufferSpeedLabel.stringValue = ""
                    }
                }
            case "cache-speed":
                if p.format == MPV_FORMAT_INT64, !spinner.isHidden {
                    let mpvBps = Double(p.data.load(as: Int64.self))
                    let readerBps = core.stream.current?.currentDownloadBytesPerSecond ?? 0
                    bufferSpeedLabel.stringValue = Self.formatBufferSpeed(Int64(max(mpvBps, readerBps)))
                }
            case "demuxer-cache-time":
                if p.format == MPV_FORMAT_DOUBLE, dur > 0 { seekBar.buffered = min(1, p.data.load(as: Double.self) / dur) }
            case "sid":
                updateSubButtonActive()
            case "eof-reached":
                if p.format == MPV_FORMAT_FLAG, p.data.load(as: Int32.self) != 0, !ended {
                    let streamFailed = core.stream.current?.didFail == true
                    let decision = CinemaPlaybackPolicy.decideEOF(
                        streamFailed: streamFailed,
                        canFallbackDirect: !retryBudget.usedDirectFallback && core.stream.current != nil,
                        canRenewFreshStream: !retryBudget.usedFreshRenewal && request != nil
                    )
                    switch decision {
                    case .fallbackDirect, .renewFreshStream, .showStreamError:
                        handleStreamFailure(detail: "网络连接中断")
                        return
                    case .markCompleted:
                        break
                    }
                    ended = true
                    setSleepPrevention(false)
                    report(["type": "ended", "pos": pos, "dur": dur], force: true)
                    if let req = request, req.hasNext, !outroDismissedThisEp {
                        if nextUpCard.isHidden {
                            nextUpCard.start(nextLabel: req.nextLabel, seconds: 6, paused: false)
                        } else {
                            nextUpCard.setPaused(false)
                        }
                        poke()
                    }
                }
            default: break
            }
            paintTime(throttleReport: true, forceText: false)
        default: break
        }
    }

    func refreshScreenEDR() {
        // Metal gpu-next + target-colorspace-hint=yes 由 libplacebo/MoltenVK 自动接管 HDR10/HLG/杜比视界色域与 EDR，
        // 这里仅同步状态标志与轻提示，绝不手动覆写 colorspace 与 libplacebo 冲突。
        let isHdrVideo = (currentGamma == "pq" || currentGamma == "hlg" || currentSigPeak > 1.05)
        let edr = (window?.screen ?? NSScreen.main)?.maximumPotentialExtendedDynamicRangeColorComponentValue ?? 1
        let want = isHdrVideo && edr > 1.01
        guard want != hdrOn else { return }
        hdrOn = want
        if want { hud.show("HDR 已开启", symbol: "sparkles", seconds: 1.8) }
    }

    func updateSubButtonActive() {
        let codec = (core.string("current-tracks/sub/codec") ?? "").lowercased()
        isAssSubtitle = ["ass", "ssa"].contains(codec)
        movableText = ["subrip", "srt", "webvtt", "mov_text", "text", "ass", "ssa"].contains(codec)
        updateSubtitleClearance()
        let sec = core.string("secondary-sid") ?? "no"
        subBtn.setActive(sec != "no" || (!inspectorPanel.isHidden && inspectorPanel.activeTab == .subtitles))
    }

    private func timeEvent() -> [String: Any] { ["type": "time", "pos": pos, "dur": dur, "paused": paused] }
    func report(_ e: [String: Any], force: Bool = false) {
        guard !closed else { return }
        var event = e
        event["sessionId"] = sessionId
        onEvent?(event)
    }

    @objc private func toggleTimeMode() {
        showRemainingTime.toggle()
        paintTime(throttleReport: true, forceText: true)
        poke()
    }

    private func paintTime(throttleReport: Bool, forceText: Bool) {
        if previewFraction == nil {
            seekBar.fraction = dur > 0 ? min(1, pos / dur) : 0
        }
        let shownPos = previewFraction.map { $0 * dur } ?? pos
        let secInt = Int(shownPos.rounded(.down))
        if forceText || secInt != lastPaintedSec {
            lastPaintedSec = secInt
            elapsedLabel.stringValue = cinemaFmtTime(shownPos)
            if dur > 0 {
                if showRemainingTime {
                    let left = max(0, dur - shownPos)
                    let endDate = Date().addingTimeInterval(left / max(0.25, speed))
                    remainBtn.title = "-\(cinemaFmtTime(left)) · \(Self.endTimeFormatter.string(from: endDate))"
                } else {
                    remainBtn.title = cinemaFmtTime(dur)
                }
            } else {
                remainBtn.title = "–:––"
            }
        }
        if !throttleReport || Date().timeIntervalSince(lastReport) >= 1.0 {
            lastReport = Date()
            report(timeEvent())
        }
    }

    private func paintVolumeIcon() {
        let sym = (muted || volume <= 0.5) ? "speaker.slash.fill" : (volume < 45 ? "speaker.wave.1.fill" : "speaker.wave.2.fill")
        muteBtn.setSymbol(sym)
    }


    // MARK: 鼠标、触控板与拖拽外挂字幕

    override func layout() {
        super.layout()
        updateSubtitleClearance()
    }

    static func subtitleLayout(height: CGFloat, dockTop: CGFloat, visible: Bool,
                               movableText: Bool) -> (bottom: CGFloat, position: Int) {
        guard visible, height > 0, dockTop > 0 else { return (0, 100) }
        // 画面始终贴满窗口、纹丝不动；只对可移动文本字幕调整 mpv 基线避开底栏，绝不挤压视频渲染视图。
        guard movableText else { return (0, 100) }
        let inset = min(height / 2, dockTop + 12)
        return (0, 100 - Int(ceil(inset * 100 / height)))
    }

    func updateSubtitleClearance() {
        guard !closed else { return }
        let visible = !chrome.isHidden
        let dockTop = bottomDock.frame.maxY > 0 ? bottomDock.frame.maxY : (visible ? 104 : 0)
        if isAssSubtitle {
            // 动漫 ASS/SSA 字幕：唤出底栏时临时开启 sub-ass-force-margins 抬高底部对白避开控制栏，隐藏后恢复原排版
            if visible && bounds.height > 120 {
                let targetMargin = max(60, Int(ceil(dockTop + 16)))
                core.setAsync("sub-use-margins", "yes")
                core.setAsync("sub-ass-force-margins", "yes")
                core.setAsync("sub-margin-y", String(targetMargin))
            } else {
                core.setAsync("sub-ass-force-margins", "no")
                core.setAsync("sub-margin-y", "46")
            }
            if lastSubPosition != userSubPos {
                core.setAsync("sub-pos", String(userSubPos))
                lastSubPosition = userSubPos
            }
            return
        }
        let target = Self.subtitleLayout(height: bounds.height, dockTop: dockTop,
                                         visible: visible, movableText: movableText)
        let desiredPos = visible ? min(userSubPos, target.position) : userSubPos
        if lastSubPosition != desiredPos {
            core.setAsync("sub-pos", String(desiredPos))
            lastSubPosition = desiredPos
        }
    }

    override var mouseDownCanMoveWindow: Bool { false }

    override func updateTrackingAreas() {
        super.updateTrackingAreas()
        trackingAreas.forEach(removeTrackingArea)
        addTrackingArea(NSTrackingArea(rect: bounds, options: [.mouseMoved, .activeInKeyWindow, .inVisibleRect], owner: self))
    }

    /// 移动鼠标绝不弹出控制栏（用户决定 ref）；仅在无操作 2.2 秒后重新藏起滞留画面上的鼠标箭头。
    override func mouseMoved(with e: NSEvent) {
        if !chromeVisible {
            scheduleCursorHide()
        }
    }

    override func rightMouseDown(with e: NSEvent) {
        let dp = danmakuBtn.convert(e.locationInWindow, from: nil)
        if chromeVisible && danmakuBtn.bounds.contains(dp) {
            showDanmakuPopoverMenu()
            return
        }
        let sp = speedBtn.convert(e.locationInWindow, from: nil)
        if chromeVisible && speedBtn.bounds.contains(sp) {
            showSpeedPopoverMenu()
            return
        }
        super.rightMouseDown(with: e)
    }

    override func mouseDown(with e: NSEvent) {
        press = e
        singleClickWork?.cancel()
        singleClickWork = nil
        takeFocus()
        // 画面上左键长按 0.34s 进入倍速快进（松手自动恢复，拖动窗体时自动取消）
        if e.clickCount == 1 && inspectorPanel.isHidden && errorCard.isHidden {
            mouseHolding = true
            mouseHoldFired = false
            mouseHoldTimer?.invalidate()
            mouseHoldTimer = Timer.scheduledTimer(withTimeInterval: 0.34, repeats: false) { [weak self] _ in
                guard let self, self.mouseHolding, !self.closed else { return }
                self.mouseHoldFired = true
                self.press = nil
                self.beginHoldBoost()
            }
        }
    }

    override func mouseDragged(with e: NSEvent) {
        guard let down = press else { return }
        let a = down.locationInWindow, b = e.locationInWindow
        guard hypot(a.x - b.x, a.y - b.y) >= 4 else { return }
        mouseHolding = false
        mouseHoldTimer?.invalidate()
        mouseHoldTimer = nil
        press = nil
        guard !isFullscreen, let window, !window.styleMask.contains(.fullScreen) else { return }
        window.performDrag(with: down)
    }

    /// 用户决定（ref / ref）：单击画面显隐控制栏（不暂停），空格暂停/播放，双击切换全屏。
    override func mouseUp(with e: NSEvent) {
        let wasMouseBoost = mouseHoldFired
        if mouseHolding || mouseHoldFired {
            cancelHoldSpeed()
        }
        if wasMouseBoost {
            press = nil
            return
        }
        guard let down = press else { return }
        press = nil
        if !inspectorPanel.isHidden {
            setInspectorHidden(true)
            takeFocus()
            poke()
            return
        }
        if down.clickCount == 2 {
            singleClickWork?.cancel()
            singleClickWork = nil
            onToggleFullscreen?()
            return
        }
        guard down.clickCount == 1 else { return }
        let work = DispatchWorkItem { [weak self] in
            guard let self, !self.closed else { return }
            if self.chromeVisible { self.hideChrome() } else { self.poke(reveal: true) }
        }
        singleClickWork = work
        DispatchQueue.main.asyncAfter(deadline: .now() + min(0.22, NSEvent.doubleClickInterval * 0.55), execute: work)
    }

    private func showSpeedPopoverMenu() {
        let menu = NSMenu()
        menu.appearance = NSAppearance(named: .darkAqua)
        let rates: [(String, Double)] = [
            ("0.5×", 0.5),
            ("0.75×", 0.75),
            ("1×（常速）", 1.0),
            ("1.25×", 1.25),
            ("1.5×", 1.5),
            ("2×", 2.0),
            ("2.5×", 2.5),
            ("3×", 3.0),
        ]
        for (title, r) in rates {
            let item = PlayerMenuActionItem(title: title) { [weak self] in
                self?.setSpeed(r)
            }
            item.state = abs(speed - r) < 0.02 ? .on : .off
            menu.addItem(item)
        }
        menu.addItem(.separator())
        menu.addItem(PlayerMenuActionItem(title: "播放与超分设置…") { [weak self] in
            self?.openPanel(.picture)
        })
        menu.popUp(positioning: nil, at: NSPoint(x: 0, y: speedBtn.bounds.height + 6), in: speedBtn)
    }

    private func showDanmakuPopoverMenu() {
        let menu = NSMenu()
        menu.appearance = NSAppearance(named: .darkAqua)

        let toggleTitle = danmakuView.enabled
            ? "关闭弹幕（\(dmTotalCount) 条）"
            : "开启弹幕（D）"
        let toggleItem = PlayerMenuActionItem(title: toggleTitle) { [weak self] in
            self?.toggleDanmaku()
        }
        toggleItem.state = danmakuView.enabled ? .on : .off
        menu.addItem(toggleItem)

        menu.addItem(.separator())

        let opSub = NSMenu()
        opSub.appearance = NSAppearance(named: .darkAqua)
        for (label, alpha) in [("轻柔 50%", 0.50), ("标准 82%", 0.82), ("清晰 96%", 0.96)] {
            let it = PlayerMenuActionItem(title: label) { [weak self] in
                self?.danmakuView.opacityLevel = CGFloat(alpha)
                UserDefaults.standard.set(alpha, forKey: "cinema.dmOpacity")
                self?.hud.show("弹幕不透明度 \(label)", symbol: "text.bubble", seconds: 1.2)
                if let self, !self.inspectorPanel.isHidden && self.inspectorPanel.activeTab == .danmaku {
                    self.rebuildInspectorBody()
                }
            }
            it.state = abs(Double(danmakuView.opacityLevel) - alpha) < 0.08 ? .on : .off
            opSub.addItem(it)
        }
        let opRoot = NSMenuItem(title: "不透明度", action: nil, keyEquivalent: "")
        opRoot.submenu = opSub
        menu.addItem(opRoot)

        let areaSub = NSMenu()
        areaSub.appearance = NSAppearance(named: .darkAqua)
        for (label, ratio) in [("1/4 屏", 0.28), ("半屏", 0.50), ("3/4 屏", 0.76)] {
            let it = PlayerMenuActionItem(title: label) { [weak self] in
                self?.danmakuView.areaRatio = CGFloat(ratio)
                UserDefaults.standard.set(ratio, forKey: "cinema.dmArea")
                self?.hud.show("弹幕区域：\(label)", symbol: "rectangle.topthird.inset.filled", seconds: 1.2)
                if let self, !self.inspectorPanel.isHidden && self.inspectorPanel.activeTab == .danmaku {
                    self.rebuildInspectorBody()
                }
            }
            it.state = abs(Double(danmakuView.areaRatio) - ratio) < 0.08 ? .on : .off
            areaSub.addItem(it)
        }
        let areaRoot = NSMenuItem(title: "显示区域", action: nil, keyEquivalent: "")
        areaRoot.submenu = areaSub
        menu.addItem(areaRoot)

        if !dmCandidates.isEmpty {
            menu.addItem(.separator())
            let srcSub = NSMenu()
            srcSub.appearance = NSAppearance(named: .darkAqua)
            for cand in dmCandidates.prefix(6) {
                let label = "\(cand.sourceTag) · \(cand.title)（\(cand.danmakuCount)）"
                let it = PlayerMenuActionItem(title: label) { [weak self] in
                    guard let self else { return }
                    self.danmakuView.enabled = true
                    self.danmakuBtn.setActive(true)
                    self.requestDanmakuLoad(query: nil, sourceKey: cand.sourceKey)
                }
                it.state = (!dmSourceKey.isEmpty && cand.sourceKey == dmSourceKey) ? .on : .off
                srcSub.addItem(it)
            }
            let srcRoot = NSMenuItem(title: "切换弹幕源（\(dmCandidates.count)）", action: nil, keyEquivalent: "")
            srcRoot.submenu = srcSub
            menu.addItem(srcRoot)
        }

        menu.addItem(.separator())
        menu.addItem(PlayerMenuActionItem(title: "搜索弹幕源与高级设置…") { [weak self] in
            self?.openPanel(.danmaku)
        })

        menu.popUp(positioning: nil, at: NSPoint(x: 0, y: danmakuBtn.bounds.height + 6), in: danmakuBtn)
    }

    override func scrollWheel(with e: NSEvent) {
        if !inspectorPanel.isHidden {
            if wheelScrubbing && (e.phase == .ended || e.phase == .cancelled) {
                wheelScrubbing = false
                previewFraction = nil
                wheelAxis = nil
            }
            super.scrollWheel(with: e)
            return
        }
        if !chromeVisible { scheduleCursorHide() }
        guard e.momentumPhase == [] else { return }
        let dx = e.scrollingDeltaX, dy = e.scrollingDeltaY
        let volSign: CGFloat = e.isDirectionInvertedFromDevice ? -1.0 : 1.0
        if e.phase == [] {
            if abs(dx) > abs(dy), dur > 0 { jump(dx > 0 ? -5 : 5) }
            else if abs(dy) > 0.1 { setVolume(volume + Double(dy * volSign) * 3.0, showHUD: true) }
            return
        }
        if e.phase == .began {
            wheelAccumX = 0; wheelAccumY = 0; wheelScrubbing = false; wheelAxis = nil; wheelTargetPos = pos
        }
        if wheelAxis == nil {
            wheelAccumX += dx; wheelAccumY += dy
            if abs(wheelAccumX) > 6 || abs(wheelAccumY) > 6 {
                wheelAxis = abs(wheelAccumX) >= abs(wheelAccumY) ? .horizontal : .vertical
            }
        }
        if wheelAxis == .horizontal && dur > 0 {
            wheelScrubbing = true
            let step = Double(dx) * (e.hasPreciseScrollingDeltas ? 0.12 : 1.5)
            wheelTargetPos = max(0, min(dur - 0.5, wheelTargetPos - step))
            previewFraction = wheelTargetPos / dur
            seekBar.fraction = wheelTargetPos / dur
            // 使用持久平滑 HUD 条显示目标时间 / 总时长 / ±偏移，避免 120Hz 刷爆 centerPulse 动画
            let deltaSec = Int((wheelTargetPos - pos).rounded())
            let sign = deltaSec >= 0 ? "+" : ""
            hud.show("\(cinemaFmtTime(wheelTargetPos)) / \(cinemaFmtTime(dur))  (\(sign)\(deltaSec)s)",
                     symbol: deltaSec >= 0 ? "goforward" : "gobackward", seconds: 0.9)
            paintTime(throttleReport: true, forceText: true)
        } else if wheelAxis == .vertical && abs(dy) > 0.3 {
            let step = Double(dy * volSign) * (e.hasPreciseScrollingDeltas ? 0.35 : 3.0)
            setVolume(volume + step, showHUD: false, useGentleHUD: true)
        }
        if e.phase == .ended || e.phase == .cancelled {
            if wheelScrubbing {
                wheelScrubbing = false
                previewFraction = nil
                seekAbsolute(wheelTargetPos)
            }
            wheelAxis = nil
        }
    }

    override func draggingEntered(_ sender: NSDraggingInfo) -> NSDragOperation {
        droppedSubtitleURLs(sender).isEmpty ? [] : .copy
    }

    override func performDragOperation(_ sender: NSDraggingInfo) -> Bool {
        guard let first = droppedSubtitleURLs(sender).first else { return false }
        core.command(["sub-add", first.path, "select", first.lastPathComponent])
        hud.show("已载入字幕：\(first.lastPathComponent)", symbol: "captions.bubble.fill", seconds: 2.0)
        updateSubButtonActive()
        takeFocus()
        return true
    }

    private func droppedSubtitleURLs(_ info: NSDraggingInfo) -> [URL] {
        let exts = Set(["ass", "ssa", "srt", "vtt", "sub"])
        let urls = (info.draggingPasteboard.readObjects(forClasses: [NSURL.self]) as? [URL]) ?? []
        return urls.filter { exts.contains($0.pathExtension.lowercased()) }
    }

    // MARK: 播放动作、弹幕与片头跳过

    func togglePause() {
        let willPause = !paused
        core.command(["cycle", "pause"])
        centerPulse.pulse(symbol: willPause ? "pause.fill" : "play.fill")
    }

    func setPaused(_ want: Bool) {
        guard !closed, paused != want else { return }
        core.set("pause", want ? "yes" : "no")
        paused = want
        playBtn.setSymbol(paused ? "play.fill" : "pause.fill")
        setSleepPrevention(!paused)
        updateNowPlaying()
        report(timeEvent(), force: true)
    }

    func seekAbsolute(_ seconds: Double, exact: Bool = true) {
        guard !closed, dur > 0 else { return }
        let t = max(0, min(dur - 0.2, seconds))
        // A buffered seek may never call the underlying reader's seek().
        // Only interrupt pending I/O for a target beyond the demuxed range.
        let buffered = max(pos, core.double("demuxer-cache-time") ?? pos)
        core.stream.current?.expectDistantSeek(t > buffered + 5)
        core.commandAsync(["seek", String(t), exact ? "absolute+exact" : "absolute"])
        pos = t
        if t < dur - 2 {
            ended = false
            if !paused { setSleepPrevention(true) }
        }
        if let outro = request?.intro?.outro, t < outro - 3 {
            outroCardShownThisEp = false
            outroEDCardShownThisEp = false
            nextUpCard.cancel()
        }
        updateNowPlaying()
        paintTime(throttleReport: false, forceText: true)
        poke()
        report(timeEvent(), force: true)
    }

    func jump(_ s: Double) {
        // 相对快进快退使用异步非阻塞关键帧寻址，115 直链拖动零主线程卡顿
        let buffered = max(pos, core.double("demuxer-cache-time") ?? pos)
        core.stream.current?.expectDistantSeek(pos + s > buffered + 5)
        core.commandAsync(["seek", String(s), "relative"])
        if s < 0 {
            ended = false
            if !paused { setSleepPrevention(true) }
        }
        centerPulse.pulse(symbol: s > 0 ? "goforward" : "gobackward", caption: s > 0 ? "+\(Int(s))s" : "\(Int(s))s")
    }

    private func setVolume(_ v: Double, showHUD: Bool, useGentleHUD: Bool = false) {
        let clamped = max(0, min(130, v.rounded()))
        volume = clamped
        if muted && clamped > 0 { core.setAsync("mute", "no") }
        core.setAsync("volume", String(format: "%.0f", clamped))
        // 防抖 350ms 写盘，根除触控板滑动时每帧同步刷 UserDefaults
        volumeSaveWork?.cancel()
        let work = DispatchWorkItem { [weak self] in
            self?.preferences.saveVolume(clamped)
        }
        volumeSaveWork = work
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.35, execute: work)
        volumeBar.fraction = clamped / 130.0
        paintVolumeIcon()
        if useGentleHUD {
            hud.show("音量 \(Int(clamped))%", symbol: clamped == 0 ? "speaker.slash.fill" : "speaker.wave.2.fill", seconds: 0.9)
        } else if showHUD {
            centerPulse.pulse(symbol: clamped == 0 ? "speaker.slash.fill" : "speaker.wave.2.fill", caption: "\(Int(clamped))%")
        }
    }

    private func toggleMute() {
        let next = !muted
        muted = next
        core.setAsync("mute", next ? "yes" : "no")
        paintVolumeIcon()
        centerPulse.pulse(symbol: next ? "speaker.slash.fill" : "speaker.wave.2.fill", caption: next ? "静音" : "\(Int(volume))%")
    }

    func setSpeed(_ rate: Double) {
        let r = max(0.25, min(3.0, (rate * 100).rounded() / 100))
        speed = r
        core.setAsync("speed", String(format: "%.2f", r))
        danmakuView.setPlaybackSpeed(r)
        UserDefaults.standard.set(r, forKey: "cinema.playbackSpeed")
        speedBtn.setLabel(r == 1.0 ? "1×" : String(format: "%.2g×", r))
        speedBtn.setActive(abs(r - 1.0) > 0.01)
        hud.show(String(format: "倍速 %.2g×", r), symbol: "gauge.with.needle", seconds: 1.1)
        if !inspectorPanel.isHidden && inspectorPanel.activeTab == .picture { rebuildInspectorBody() }
    }

    private func skipIntroOrChapter() {
        if let intro = request?.intro, let end = intro.end, end > pos + 2, pos <= end + 5 {
            autoSkippedThisEp = true
            autoSkipCountdownStart = nil
            seekAbsolute(end)
            skipIntroPill.hidePill()
            hud.show("已跳过片头", symbol: "forward.frame.fill", seconds: 1.3)
            return
        }
        if let introEnd = request?.chapters.first(where: { $0.marker == "IntroEnd" && $0.start > pos + 2 && $0.start - pos <= 180 }) {
            seekAbsolute(introEnd.start)
            skipIntroPill.hidePill()
            hud.show("已跳过片头", symbol: "forward.frame.fill", seconds: 1.3)
            return
        }
        if let nextCh = seekBar.chapters.first(where: { $0.time > pos + 3 && $0.time - pos <= 150 }) {
            seekAbsolute(nextCh.time, exact: false)
            hud.show("跳至 \(nextCh.title)", symbol: "forward.frame.fill", seconds: 1.4)
            return
        }
        seekAbsolute(min(dur > 0 ? dur - 1 : pos + skipStepSeconds, pos + skipStepSeconds), exact: false)
        hud.show("快进 +\(Int(skipStepSeconds)) 秒", symbol: "forward.frame.fill", seconds: 1.2)
    }

    private func checkIntroOutroState() {
        let intro = request?.intro
        if let intro, let end = intro.end, end > intro.start + 10, pos >= max(0, intro.start - 1), pos < end - 2 {
            let span = max(1, end - intro.start)
            let frac = max(0, min(1, (pos - intro.start) / span))
            let remaining = max(0, end - pos)

            if autoSkipIntro && !autoSkippedThisEp && !autoSkipCancelledThisEp && !paused {
                // 对照 animeko：自动跳过前给 4 秒可取消窗口，想听新 OP 或最终话可随手按取消/Esc 拦截
                let countdown: Double = 4.0
                if autoSkipCountdownStart == nil {
                    autoSkipCountdownStart = pos
                }
                let elapsed = max(0, pos - (autoSkipCountdownStart ?? pos))
                if elapsed >= countdown || remaining <= 2.5 {
                    autoSkippedThisEp = true
                    autoSkipCountdownStart = nil
                    skipIntroPill.hidePill()
                    seekAbsolute(end, exact: false)
                    hud.show("已自动跳过片头", symbol: "forward.frame.fill", seconds: 1.6)
                } else {
                    let leftSec = Int(ceil(countdown - elapsed))
                    skipIntroPill.updateAutoCountdown(secondsLeft: leftSec, progress: frac)
                }
            } else {
                autoSkipCountdownStart = nil
                skipIntroPill.updateManual(remaining: remaining, progress: frac)
            }
        } else {
            autoSkipCountdownStart = nil
            skipIntroPill.hidePill()
        }
        // 片尾逻辑升级：
        // 1) 检测到片尾曲 ED 起点（intro.outro）时立刻展示轻柔「跳过片尾 · 下一集」卡片（不强行倒计时切走）；
        // 2) 到全片最后 16 秒时无缝升级为 8 秒自动连播倒计时（带下集剧照缩略图）。
        if !outroDismissedThisEp, !paused, let req = request, req.hasNext, dur > 120 {
            let nextStill: String? = {
                if let idx = req.episodes.firstIndex(where: { $0.id == req.id }), idx + 1 < req.episodes.count {
                    return req.episodes[idx + 1].still
                }
                return nil
            }()
            let countdownAt = max(dur - 16, (intro?.outro ?? dur) + 75)
            if !outroCardShownThisEp && pos >= min(dur - 10, countdownAt) {
                outroCardShownThisEp = true
                outroEDCardShownThisEp = true
                nextUpCard.start(nextLabel: req.nextLabel, stillURL: nextStill, seconds: 8, paused: paused)
            } else if !outroEDCardShownThisEp, let edStart = intro?.outro, edStart > 60, edStart < dur - 24, pos >= edStart {
                outroEDCardShownThisEp = true
                nextUpCard.showGentleEDSkip(nextLabel: req.nextLabel, stillURL: nextStill)
            }
        }
    }

    func saveCurrentPosAsIntroEnd() {
        guard let sid = request?.seriesId, !sid.isEmpty, pos >= 10, pos <= 600 else {
            hud.show("请在正片前 10 分钟内标记片头终点", symbol: "info.circle", seconds: 2.0)
            return
        }
        let start = max(0, pos - 90)
        let existingOutro = request?.intro?.outro
        request?.intro = CinemaIntroRange(start: start, end: pos, outro: existingOutro, source: "learned")
        seekBar.introRange = (start, pos)
        report(["type": "save_intro", "series_id": sid, "start": start, "end": pos], force: true)
        hud.show("已记住本剧片头终点 \(cinemaFmtTime(pos))", symbol: "checkmark.circle.fill", seconds: 1.8)
    }


    // MARK: 弹幕匹配、Anime4K 与看番问虹夏

    func requestDanmakuLoad(query: String?, sourceKey: String?, silent: Bool = false) {
        guard let req = request else { return }
        dmLoadingForId = req.id
        dmLastError = ""
        if !silent {
            hud.show(query != nil ? "正在搜索弹幕源…" : "正在匹配弹幕…", symbol: "text.bubble", seconds: 1.8)
        }
        var payload: [String: Any] = ["type": "load_danmaku", "id": req.id]
        if let q = query, !q.isEmpty { payload["query"] = q }
        if let sk = sourceKey, !sk.isEmpty { payload["source_key"] = sk }
        report(payload, force: true)
        if !inspectorPanel.isHidden && inspectorPanel.activeTab == .danmaku { rebuildInspectorBody() }
    }

    func toggleDanmaku() {
        let want = !danmakuView.enabled
        danmakuView.enabled = want
        danmakuBtn.setActive(want)
        UserDefaults.standard.set(want, forKey: "cinema.dmDefaultOn")
        pushSeriesPref(["dm_on": want])
        if want {
            if let req = request, dmLoadedItemId != req.id {
                requestDanmakuLoad(query: nil, sourceKey: nil)
            } else {
                danmakuView.reset(to: pos)
                hud.show("弹幕已开启（\(dmTotalCount) 条）", symbol: "text.bubble.fill", seconds: 1.3)
            }
        } else {
            hud.show("弹幕已关闭", symbol: "text.bubble", seconds: 1.1)
        }
        refreshDanmakuHeatmap()
        if !inspectorPanel.isHidden && inspectorPanel.activeTab == .danmaku { rebuildInspectorBody() }
        poke()
    }

    func deliverDanmaku(
        itemId: String, ok: Bool, items: [CinemaDanmakuItem], totalCount: Int,
        matchedTitle: String, episodeTitle: String, sourceKey: String,
        candidates: [CinemaDanmakuCandidate], error: String?
    ) {
        // 严格防串集：非当前播放集的旧响应直接丢弃
        guard let req = request, (itemId.isEmpty || itemId == req.id) else { return }
        dmLoadingForId = ""
        if !candidates.isEmpty { dmCandidates = candidates }
        if !ok || (error != nil && !(error!.isEmpty)) {
            // 失败绝不标记为 dmLoadedItemId，保证下次再按 D 或点重试立刻重拉！
            dmLastError = error ?? "弹幕加载失败"
            hud.show(dmLastError, symbol: "exclamationmark.triangle", seconds: 2.6)
            if !inspectorPanel.isHidden && inspectorPanel.activeTab == .danmaku { rebuildInspectorBody() }
            return
        }
        dmLoadedItemId = req.id
        dmMatchedTitle = matchedTitle
        dmEpisodeTitle = episodeTitle
        dmSourceKey = sourceKey
        dmTotalCount = totalCount > 0 ? totalCount : items.count
        dmLastError = ""
        danmakuView.load(items, at: pos)
        refreshDanmakuHeatmap()
        // 对照 NipaPlay-Reload：本地分析空降指挥弹幕，无 Emby/章节片头时自动回填片头跳过
        if let dmIntro = CinemaDanmakuIntroDetector.detect(items: items, duration: dur) {
            mergeIntroCandidate(dmIntro)
        }
        if danmakuView.enabled {
            let short = [matchedTitle, episodeTitle].filter { !$0.isEmpty }.joined(separator: " · ")
            hud.show("弹幕 \(dmTotalCount) 条" + (short.isEmpty ? "" : " · \(short)"), symbol: "text.bubble.fill", seconds: 2.0)
        }
        if !inspectorPanel.isHidden && inspectorPanel.activeTab == .danmaku { rebuildInspectorBody() }
    }

    func adjustDanmakuOffset(_ delta: Double?) {
        let next = delta == nil ? 0 : ((danmakuView.timeOffset + delta!) * 10).rounded() / 10
        danmakuView.timeOffset = next
        pushSeriesPref(["dm_offset": next])
        hud.show(next == 0 ? "弹幕时间偏移已归零" : String(format: "弹幕偏移 %+.1f 秒", next), symbol: "clock.arrow.2.circlepath", seconds: 1.3)
        if !inspectorPanel.isHidden && inspectorPanel.activeTab == .danmaku { rebuildInspectorBody() }
    }

    func setAnime4K(_ preset: Anime4KPreset) {
        anime4k = preset
        if let sid = request?.seriesId, !sid.isEmpty {
            UserDefaults.standard.set(preset.rawValue, forKey: "cinema.series.\(sid).anime4k")
        }
        pushSeriesPref(["anime4k": preset.rawValue])
        let ok = core.applyAnime4K(preset)
        hud.show(ok ? "Anime4K：\(preset.shortLabel)" : "未找到着色器文件", symbol: "sparkles", seconds: 1.6)
        if !inspectorPanel.isHidden && inspectorPanel.activeTab == .picture { rebuildInspectorBody() }
    }

    private func cycleAnime4K() {
        let all = Anime4KPreset.allCases
        let idx = all.firstIndex(of: anime4k) ?? 0
        setAnime4K(all[(idx + 1) % all.count])
    }

    /// 问虹夏（⇧D）：有字幕时带台词，无字幕时也允许带当前片名与时间点；仅暂停不销毁播放窗，聊完可直接续播。
    func askNijikaCurrentLine() {
        let primary = (core.string("sub-text") ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        let secondary = (core.string("secondary-sub-text") ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        setPaused(true)
        let title = request?.title ?? "影厅"
        report(["type": "ask_nijika", "title": title, "pos": pos, "line": primary, "secondary": secondary], force: true)
    }

    func stepEpisodeFromMenu(delta: Int) {
        if delta > 0 {
            if request?.hasNext == true { askNext() }
        } else {
            if request?.hasPrev == true { askPrev() }
        }
    }

    func currentChapterIndex() -> Int {
        let chs = seekBar.chapters
        guard !chs.isEmpty else { return -1 }
        var cur = 0
        for (i, ch) in chs.enumerated() where ch.time <= pos + 0.8 {
            cur = i
        }
        return cur
    }

    func jumpToChapter(index: Int) {
        let chs = seekBar.chapters
        guard index >= 0 && index < chs.count else { return }
        let target = chs[index]
        let mpvCh = core.chapters()
        if index < mpvCh.count && abs(mpvCh[index].time - target.time) < 1.0 {
            // 对照 NipaPlay-Reload：优先走 mpv 原生章节索引关键帧秒切，免去网络流 exact seek 延迟
            core.set("chapter", "\(index)")
            pos = target.time
            updateNowPlaying()
            paintTime(throttleReport: false, forceText: true)
            report(timeEvent(), force: true)
        } else {
            seekAbsolute(target.time, exact: false)
        }
        hud.show("章节：\(target.title)", symbol: "list.bullet.indent", seconds: 1.4)
        poke()
    }

    private func stepChapter(_ delta: Int) {
        let chs = seekBar.chapters
        guard !chs.isEmpty else { jump(delta > 0 ? skipStepSeconds : -skipStepSeconds); return }
        if delta > 0 {
            if let idx = chs.firstIndex(where: { $0.time > pos + 2 }) {
                jumpToChapter(index: idx)
            }
        } else {
            if let idx = chs.lastIndex(where: { $0.time < pos - 3 }) {
                jumpToChapter(index: idx)
            } else {
                jumpToChapter(index: 0)
            }
        }
    }

    private func askPrev() { nextUpCard.cancel(); report(["type": "prev", "pos": pos, "dur": dur], force: true) }
    private func askNext() { nextUpCard.cancel(); report(["type": "next", "pos": pos, "dur": dur], force: true) }

    // MARK: 轨道、按剧记忆与在线字幕

    private func pushSeriesPref(_ dict: [String: Any]) {
        guard let sid = request?.seriesId, !sid.isEmpty else { return }
        var body = dict
        body["type"] = "save_prefs"
        body["series_id"] = sid
        report(body, force: true)
    }

    func trackPrefToken(_ t: (id: String, label: String, lang: String, selected: Bool, external: Bool)) -> String {
        !t.lang.isEmpty ? t.lang : t.label
    }

    func cycleTrack(_ kind: String) {
        core.command(["cycle", kind == "sub" ? "sid" : "aid"])
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.12) { [weak self] in
            guard let self else { return }
            let cur = self.core.tracks(kind).first { $0.selected }
            let tok = cur.map(self.trackPrefToken) ?? "no"
            self.saveLocalAndRemotePref(kind == "sub" ? "sub_lang" : "audio_lang", value: tok)
            self.updateSubButtonActive()
            self.hud.show(kind == "sub" ? "字幕：\(cur?.label ?? "关")" : "音轨：\(cur?.label ?? "无")",
                          symbol: kind == "sub" ? "captions.bubble" : "waveform", seconds: 1.5)
            if !self.inspectorPanel.isHidden { self.rebuildInspectorBody() }
        }
    }

    private func cycleSecondarySub() {
        core.command(["cycle", "secondary-sid"])
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.12) { [weak self] in
            guard let self else { return }
            let secId = self.core.string("secondary-sid") ?? "no"
            let hit = self.core.tracks("sub").first { $0.id == secId }
            self.saveLocalAndRemotePref("sec_sub_lang", value: hit.map(self.trackPrefToken) ?? "no")
            self.updateSubButtonActive()
            self.hud.show("次字幕：\(hit?.label ?? "关")", symbol: "captions.bubble.fill", seconds: 1.5)
            if !self.inspectorPanel.isHidden { self.rebuildInspectorBody() }
        }
    }

    func saveLocalAndRemotePref(_ key: String, value: String) {
        if let sid = request?.seriesId, !sid.isEmpty {
            UserDefaults.standard.set(value, forKey: "cinema.series.\(sid).\(key)")
        }
        pushSeriesPref([key: value])
    }

    private func readSeriesPref(_ key: String, remoteFallback: String) -> String {
        if !remoteFallback.isEmpty { return remoteFallback }
        guard let sid = request?.seriesId, !sid.isEmpty else { return "" }
        return UserDefaults.standard.string(forKey: "cinema.series.\(sid).\(key)") ?? ""
    }

    private func applySeriesTrackPrefs() {
        let sp = request?.seriesPrefs ?? CinemaSeriesPrefs()
        let audioTracks = core.tracks("audio")
        let audioPref = readSeriesPref("audio_lang", remoteFallback: sp.audioLang)
        if !audioPref.isEmpty, let hit = audioTracks.first(where: { $0.lang == audioPref || $0.label == audioPref }) {
            if !hit.selected { core.set("aid", hit.id) }
        } else {
            let candidates = audioTracks.map {
                CinemaAudioTrackCandidate(id: $0.id, label: $0.label, lang: $0.lang, selected: $0.selected)
            }
            if let bestId = CinemaPlaybackPolicy.preferredOriginalAudioTrack(
                tracks: candidates,
                originalLanguage: request?.originalLanguage
            ), audioTracks.first(where: { $0.id == bestId })?.selected != true {
                core.set("aid", bestId)
            }
        }
        let subPref = readSeriesPref("sub_lang", remoteFallback: sp.subLang)
        if subPref == "no" { core.set("sid", "no") }
        else if !subPref.isEmpty, let hit = core.tracks("sub").first(where: { $0.lang == subPref || $0.label == subPref }) {
            core.set("sid", hit.id)
        }
        let secPref = readSeriesPref("sec_sub_lang", remoteFallback: sp.secSubLang)
        if secPref == "no" {
            core.set("secondary-sid", "no")
        } else if !secPref.isEmpty {
            let primaryId = core.string("sid") ?? ""
            if let hit = core.tracks("sub").first(where: { $0.id != primaryId && ($0.lang == secPref || $0.label == secPref) }) {
                core.set("secondary-sid", hit.id)
            }
        }
        // 恢复按集持久化的字幕时间轴偏移（优先远端 epSubOffsets，其次本地 UserDefaults）
        if let req = request {
            let remoteOffset = sp.epSubOffsets[req.id]
            let localKey = "cinema.subDelay.\(req.id)"
            let localOffset = UserDefaults.standard.object(forKey: localKey) as? Double
            let restored = remoteOffset ?? localOffset ?? 0
            core.set("sub-delay", String(format: "%.2f", restored))
        }
        updateSubButtonActive()
    }

    func adjustSubDelay(_ delta: Double?) {
        let next = delta == nil ? 0 : round(((core.double("sub-delay") ?? 0) + delta!) * 100) / 100
        core.set("sub-delay", String(format: "%.2f", next))
        if let req = request {
            request?.seriesPrefs.epSubOffsets[req.id] = next
            preferences.saveOffset(series: req.seriesId, item: req.id, offset: next)
        }
        hud.show(abs(next) < 0.01 ? "字幕偏移已归零" : String(format: "字幕偏移 %+.1f 秒", next), symbol: "clock.arrow.2.circlepath", seconds: 1.3)
        if !inspectorPanel.isHidden && inspectorPanel.activeTab == .subtitles { rebuildInspectorBody() }
    }

    func setSubScale(_ s: Double) {
        subScale = max(0.6, min(1.8, s))
        core.set("sub-scale", String(format: "%.2f", subScale))
        danmakuView.subtitleScale = subScale
        UserDefaults.standard.set(subScale, forKey: "cinema.subScale")
        hud.show("字幕大小 \(Int(subScale * 100))%", symbol: "textformat.size", seconds: 1.2)
        if !inspectorPanel.isHidden && inspectorPanel.activeTab == .subtitles { rebuildInspectorBody() }
    }

    func applyAspect(_ preset: AspectPreset) {
        aspectPreset = preset
        switch preset {
        case .fit: core.set("video-aspect-override", "-1"); core.set("panscan", "0")
        case .fill: core.set("video-aspect-override", "-1"); core.set("panscan", "1")
        case .r16x9: core.set("panscan", "0"); core.set("video-aspect-override", "16:9")
        case .r4x3: core.set("panscan", "0"); core.set("video-aspect-override", "4:3")
        }
        hud.show("画面：\(preset.label)", symbol: "aspectratio", seconds: 1.2)
        if !inspectorPanel.isHidden && inspectorPanel.activeTab == .picture { rebuildInspectorBody() }
    }

    func toggleNightAudio() {
        nightAudioOn.toggle()
        core.set("af", nightAudioOn ? "lavfi=[dynaudnorm=f=75:g=25:p=0.55]" : "")
        hud.show(nightAudioOn ? "夜间人声均衡已开启" : "夜间人声均衡已关闭", symbol: "moon.stars", seconds: 1.4)
        if !inspectorPanel.isHidden && (inspectorPanel.activeTab == .audio || inspectorPanel.activeTab == .picture) {
            rebuildInspectorBody()
        }
    }

    func toggleABLoop() {
        core.commandAsync(["ab-loop"])
        abState = (abState + 1) % 3
        let msg: String
        switch abState {
        case 1:
            abPointA = pos
            abPointB = nil
            seekBar.abLoopRange = (pos, nil)
            msg = "A-B 起点 \(cinemaFmtTime(pos))"
        case 2:
            abPointB = pos
            if let a = abPointA {
                seekBar.abLoopRange = (min(a, pos), max(a, pos))
                msg = "A-B 循环 \(cinemaFmtTime(min(a, pos))) → \(cinemaFmtTime(max(a, pos)))"
            } else {
                msg = "A-B 循环中"
            }
        default:
            abPointA = nil
            abPointB = nil
            seekBar.abLoopRange = nil
            msg = "A-B 循环已清除"
        }
        hud.show(msg, symbol: "repeat", seconds: 1.5)
        if !inspectorPanel.isHidden && inspectorPanel.activeTab == .picture { rebuildInspectorBody() }
    }

    func takeScreenshot() {
        guard let dir = FileManager.default.urls(for: .picturesDirectory, in: .userDomainMask).first?
            .appendingPathComponent("箱庭截图", isDirectory: true) else { return }
        try? FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        let df = DateFormatter(); df.dateFormat = "yyyyMMdd-HHmmss"
        let safe = (request?.title ?? "cinema").replacingOccurrences(of: "/", with: "-").prefix(36)
        let file = dir.appendingPathComponent("\(safe)-\(df.string(from: Date())).png")
        core.commandAsync(["screenshot-to-file", file.path, "subtitles"])
        // 对照 animeko：后台读取刚落盘的截图，左下角弹出缩略图 + 一键复制剪贴板/访达定位浮卡
        loadScreenshotPreview(file: file, attempt: 0)
    }

    private func loadScreenshotPreview(file: URL, attempt: Int) {
        let delay = attempt == 0 ? 0.14 : 0.16
        DispatchQueue.global(qos: .userInitiated).asyncAfter(deadline: .now() + delay) { [weak self] in
            if let img = NSImage(contentsOf: file), img.size.width > 10 {
                DispatchQueue.main.async { [weak self] in
                    guard let self, !self.closed else { return }
                    self.screenshotToast.show(file: file, image: img)
                }
            } else if attempt < 4 {
                DispatchQueue.main.async { [weak self] in
                    self?.loadScreenshotPreview(file: file, attempt: attempt + 1)
                }
            } else {
                DispatchQueue.main.async { [weak self] in
                    self?.hud.show("已保存截图至 图片/箱庭截图", symbol: "camera.fill", seconds: 1.8)
                }
            }
        }
    }

    func toggleStatsHUD() {
        if showingShortcutGuide {
            showingShortcutGuide = false
            statsBox.isHidden = false
        } else {
            statsBox.isHidden.toggle()
        }
        statsTimer?.invalidate()
        statsTimer = nil
        if !statsBox.isHidden {
            refreshStats()
            statsTimer = Timer.scheduledTimer(withTimeInterval: 1.0, repeats: true) { [weak self] _ in self?.refreshStats() }
        }
        if !inspectorPanel.isHidden && inspectorPanel.activeTab == .picture { rebuildInspectorBody() }
    }
    private func refreshStats() {
        statsLabel.stringValue = core.mediaStats(hdrOn: hdrOn)
        refreshHUDTelemetry()
    }

    private func refreshHUDTelemetry() {
        guard !closed else { return }
        let compact = core.mediaTelemetry(hdrOn: hdrOn).compactLine
        telemetryBtn.isHidden = compact.isEmpty
        if !compact.isEmpty {
            telemetryBtn.setLabel(compact)
            telemetryBtn.setActive(!statsBox.isHidden && !showingShortcutGuide)
        }
    }

    private func updateHUDTelemetryTimer() {
        hudTelemetryTimer?.invalidate()
        hudTelemetryTimer = nil
        guard !closed, chromeVisible else { return }
        refreshHUDTelemetry()
        hudTelemetryTimer = Timer.scheduledTimer(withTimeInterval: 1.0, repeats: true) { [weak self] _ in
            self?.refreshHUDTelemetry()
        }
    }

    func openOnlineSubtitleSearch(lang: String = "chi") {
        guard let req = request else { return }
        subSearchLang = lang
        subSearching = true
        subSearchError = ""
        subSearchItems = []
        report(["type": "search_subs", "id": req.id, "lang": lang], force: true)
        if !inspectorPanel.isHidden && inspectorPanel.activeTab == .subtitles { rebuildInspectorBody() }
    }

    func deliverSubtitleSearch(itemId: String, lang: String, items: [CinemaRemoteSubItem], contextHint: String? = nil, error: String?) {
        guard let req = request, (itemId.isEmpty || itemId == req.id) else { return }
        subSearching = false
        subSearchLang = lang
        subSearchItems = items
        subSearchContextHint = contextHint ?? ""
        subSearchError = error ?? ""
        if !inspectorPanel.isHidden && inspectorPanel.activeTab == .subtitles { rebuildInspectorBody() }
    }

    func deliverDownloadedSubtitle(_ sub: CinemaSubtitlePayload?, itemId: String, secondary: Bool, error: String?) {
        guard let req = request, (itemId.isEmpty || itemId == req.id) else { return }
        subDownloading = false
        if let error, !error.isEmpty {
            hud.show("字幕下载失败：\(error)", symbol: "exclamationmark.triangle.fill", seconds: 2.5)
            if !inspectorPanel.isHidden && inspectorPanel.activeTab == .subtitles { rebuildInspectorBody() }
            return
        }
        guard let sub, let dir = subDir else { return }
        extraSubCounter += 1
        let ext = ["ass", "ssa", "srt", "vtt"].contains(sub.ext) ? sub.ext : "srt"
        let file = dir.appendingPathComponent("online-\(extraSubCounter).\(ext)")
        let prevIds = Set(core.tracks("sub").map(\.id))
        guard (try? sub.text.write(to: file, atomically: true, encoding: .utf8)) != nil else { return }
        core.command(["sub-add", file.path, secondary ? "auto" : "select", sub.label, sub.lang])
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.12) { [weak self] in
            guard let self else { return }
            let added = self.core.tracks("sub").first { !prevIds.contains($0.id) } ?? self.core.tracks("sub").last
            if secondary, let added {
                self.core.set("secondary-sid", added.id)
                self.saveLocalAndRemotePref("sec_sub_lang", value: self.trackPrefToken(added))
            } else if let added {
                self.saveLocalAndRemotePref("sub_lang", value: self.trackPrefToken(added))
            }
            self.updateSubButtonActive()
            if !self.inspectorPanel.isHidden { self.rebuildInspectorBody() }
        }
        hud.show(secondary ? "已叠加次字幕：\(sub.label)" : "已切换字幕：\(sub.label)", symbol: "captions.bubble.fill", seconds: 2.0)
    }


    // MARK: 四合一右侧玻璃侧边面板（选集 · 字幕 · 弹幕 · 画面）

    func setInspectorHidden(_ hidden: Bool) {
        inspectorPanel.isHidden = hidden
        let trail: CGFloat = hidden ? -28 : -384
        skipPillTrailingConstraint?.constant = trail
        nextUpTrailingConstraint?.constant = trail
        updateSubButtonActive()
    }

    private func toggleInspector() {
        if inspectorPanel.isHidden {
            openPanel((request?.episodes.count ?? 0) > 1 ? .episodes : .audio)
        } else {
            setInspectorHidden(true)
            takeFocus()
            poke()
        }
    }

    private func openPanel(_ tab: CinemaPanelTab) {
        if !inspectorPanel.isHidden && inspectorPanel.activeTab == tab {
            setInspectorHidden(true)
            takeFocus()
            poke()
            return
        }
        setInspectorHidden(false)
        inspectorPanel.activeTab = tab
        rebuildInspectorBody(preserveScroll: false)
        idleTimer?.invalidate()
        cursorHideTimer?.invalidate()
        takeFocus()
    }

    // MARK: 键盘快捷键（100% 单向就地消费，零递归风险）

    private func handleEscape() {
        if !inspectorPanel.isHidden { setInspectorHidden(true); takeFocus(); poke(); return }
        if !statsBox.isHidden {
            showingShortcutGuide = false
            statsBox.isHidden = true
            statsTimer?.invalidate()
            statsTimer = nil
            if !inspectorPanel.isHidden && inspectorPanel.activeTab == .picture { rebuildInspectorBody() }
            return
        }
        if autoSkipCountdownStart != nil {
            autoSkipCancelledThisEp = true
            autoSkipCountdownStart = nil
            hud.show("本集不自动跳过片头", symbol: "hand.raised", seconds: 1.4)
            checkIntroOutroState()
            return
        }
        if !nextUpCard.isHidden { outroDismissedThisEp = true; nextUpCard.cancel(); return }
        if isFullscreen { onToggleFullscreen?(); return }
        close()
    }

    override func keyDown(with e: NSEvent) {
        if window?.firstResponder is NSTextView { return }
        let mods = e.modifierFlags.intersection([.shift, .command, .option, .control])
        // 仅含 ⌘ 的系统菜单快捷键（⌘W / ⌘Q / ⌘M / ⌃⌘F 等）先兜底 ⌘W/⌘M（隐藏交通灯后不依赖按钮状态），其余交菜单校验
        if mods.contains(.command) {
            if mods == .command {
                switch e.charactersIgnoringModifiers?.lowercased() {
                case "w": close(); return
                case "m": window?.miniaturize(nil); return
                default: break
                }
            }
            _ = NSApp.mainMenu?.performKeyEquivalent(with: e)
            return
        }
        if mods.contains(.control) || mods.contains(.option) { return }
        let shift = mods.contains(.shift)
        switch e.keyCode {
        case 36 where switchAttempt != nil, 76 where switchAttempt != nil:
            resolveSwitch(retry: true)
        case 53: handleEscape()
        case 49: if !e.isARepeat { togglePause() }
        case 33: shift ? stepChapter(-1) : setSpeed(speed - 0.25) // [ / ⇧[（兼容中文输入法）
        case 30: shift ? stepChapter(1) : setSpeed(speed + 0.25)  // ] / ⇧]（兼容中文输入法）
        case 44: if !e.isARepeat { toggleShortcutGuide() }        // / / ?（兼容中文输入法）
        case 47: core.command(["frame-step"]); centerPulse.pulse(symbol: "forward.frame")
        case 43: core.command(["frame-back-step"]); centerPulse.pulse(symbol: "backward.frame")
        case 123: jump(shift ? -30 : -10)
        case 124:
            if shift { jump(30); return }
            if !e.isARepeat && !rightHolding {
                rightHolding = true
                rightHoldFired = false
                rightHoldTimer?.invalidate()
                rightHoldTimer = Timer.scheduledTimer(withTimeInterval: 0.26, repeats: false) { [weak self] _ in
                    guard let self, self.rightHolding else { return }
                    self.rightHoldFired = true
                    self.beginHoldBoost()
                }
            }
        case 126: setVolume(volume + (shift ? 1 : 5), showHUD: true)
        case 125: setVolume(volume - (shift ? 1 : 5), showHUD: true)
        case 51: if !e.isARepeat { setSpeed(1.0) }
        case 116: stepChapter(-1)
        case 121: stepChapter(1)
        default:
            switch e.charactersIgnoringModifiers?.lowercased() {
            case "f": if !e.isARepeat { onToggleFullscreen?() }
            case "k": if !e.isARepeat { togglePause() }
            case "m": if !e.isARepeat { toggleMute() }
            case "c": if !e.isARepeat { shift ? cycleSecondarySub() : cycleTrack("sub") }
            case "a": if !e.isARepeat { cycleTrack("audio") }
            case "n": if !e.isARepeat, request?.hasNext == true { askNext() }
            case "p": if !e.isARepeat, request?.hasPrev == true { askPrev() }
            case "e": if !e.isARepeat, (request?.episodes.count ?? 0) > 1 { openPanel(.episodes) }
            case "h":
                if !e.isARepeat, seekBar.chapters.count > 1 {
                    showChaptersSection = true
                    openPanel(.picture)
                }
            case "1": if !e.isARepeat { setSpeed(1.0) }
            case "2": if !e.isARepeat { setSpeed(2.0) }
            case "3": if !e.isARepeat { setSpeed(3.0) }
            case "d": if !e.isARepeat { shift ? askNijikaCurrentLine() : toggleDanmaku() }
            case "g": if !e.isARepeat { cycleAnime4K() }
            case "s": if !e.isARepeat { shift ? takeScreenshot() : skipIntroOrChapter() }
            case "[", "{": shift ? stepChapter(-1) : setSpeed(speed - 0.25)
            case "]", "}": shift ? stepChapter(1) : setSpeed(speed + 0.25)
            case "z": shift ? adjustSubDelay(nil) : adjustSubDelay(-0.1)
            case "x": adjustSubDelay(0.1)
            case "t": if !e.isARepeat { shift ? onToggleMiniMode?() : onToggleFloatOnTop?() }
            case "v":
                if !e.isARepeat {
                    let all = AspectPreset.allCases
                    applyAspect(all[(aspectPreset.rawValue + 1) % all.count])
                }
            case "i": if !e.isARepeat { toggleStatsHUD() }
            case "?", "/": if !e.isARepeat { toggleShortcutGuide() }
            case "l": if !e.isARepeat { toggleABLoop() }
            case ".": core.command(["frame-step"]); centerPulse.pulse(symbol: "forward.frame")
            case ",": core.command(["frame-back-step"]); centerPulse.pulse(symbol: "backward.frame")
            default: break // 未绑定单键静默吞掉：不哔声、不冒泡
            }
        }
    }

    private func beginHoldBoost() {
        speedBeforeHold = speed
        holdResumedFromPause = paused
        if paused {
            core.setAsync("pause", "no")
        }
        let boost = holdBoostSpeed
        core.setAsync("speed", String(format: "%.2f", boost))
        danmakuView.setPlaybackSpeed(boost)
        holdBadge.show(String(format: "%.2g× 倍速快进中", boost), symbol: "forward.fill", seconds: 0)
    }

    func cancelHoldSpeed() {
        rightHoldTimer?.invalidate()
        rightHoldTimer = nil
        mouseHoldTimer?.invalidate()
        mouseHoldTimer = nil
        let wasBoosted = rightHoldFired || mouseHoldFired
        rightHolding = false
        rightHoldFired = false
        mouseHolding = false
        mouseHoldFired = false
        if wasBoosted {
            if !closed {
                core.setAsync("speed", String(format: "%.2f", speedBeforeHold))
                danmakuView.setPlaybackSpeed(speedBeforeHold)
                if holdResumedFromPause {
                    core.setAsync("pause", "yes")
                }
            }
            holdResumedFromPause = false
            holdBadge.hide()
        }
    }

    private func toggleShortcutGuide() {
        showingShortcutGuide.toggle()
        if showingShortcutGuide {
            statsTimer?.invalidate(); statsTimer = nil
            statsLabel.stringValue = [
                "快捷键一览（再按 ? 关闭）",
                "空格 / K  播放暂停    ← / →  ±10s（长按 → 倍速）",
                "↑ / ↓  音量 ±5%（⇧ 微调 ±1%）   1/2/3  倍速直达",
                "S  跳过片头 / 章节    ⇧S  截图（可一键复制）",
                "C / ⇧C  主/次字幕    Z / X  字幕偏移（⇧Z 归零）",
                "D  弹幕开关          ⇧D  问虹夏当前台词",
                "E  选集   H  章节列表   A  音轨   G  Anime4K",
                "[ / ]  倍速（⇧ 切章节）  N / P  下/上一集",
                "T  窗口置顶   F  刘海全屏   I  媒体参数",
            ].joined(separator: "\n")
            statsBox.isHidden = false
            poke()
        } else {
            statsBox.isHidden = true
        }
    }

    override func keyUp(with e: NSEvent) {
        if window?.firstResponder is NSTextView { return }
        if e.keyCode == 124 && rightHolding {
            let wasFired = rightHoldFired
            cancelHoldSpeed()
            if !wasFired { jump(10) }
        }
        // 其余按键松开一律静默结束，绝不调 super.keyUp
    }

    // MARK: 控制栏显隐（字幕固定舒适边距，不再随鼠标乱跳）

    private func pointerOverControls() -> Bool {
        guard let win = window else { return false }
        let pt = convert(win.mouseLocationOutsideOfEventStream, from: nil)
        guard bounds.contains(pt) else { return false }
        if bottomDock.frame.insetBy(dx: -8, dy: -8).contains(pt) { return true }
        return pt.y > bounds.height - (topInset + 64)
    }

    private func scheduleCursorHide() {
        cursorHideTimer?.invalidate()
        guard !closed, !chromeVisible, !paused, errorCard.isHidden, inspectorPanel.isHidden else { return }
        cursorHideTimer = Timer.scheduledTimer(withTimeInterval: 2.2, repeats: false) { [weak self] _ in
            guard let self, !self.closed, !self.chromeVisible, !self.paused,
                  self.errorCard.isHidden, self.inspectorPanel.isHidden,
                  !self.isMenuTracking, !self.seekBar.isDragging,
                  NSApp.isActive, self.window?.isKeyWindow == true else { return }
            NSCursor.setHiddenUntilMouseMoves(true)
        }
    }

    private func hideChrome() {
        idleTimer?.invalidate()
        cursorHideTimer?.invalidate()
        guard !isMenuTracking, !seekBar.isDragging else { return }
        seekBar.hideTip()
        if chromeVisible {
            chromeVisible = false
            updateHUDTelemetryTimer()
            danmakuView.chromeVisible = false
            chrome.interactive = false
            skipIntroPill.setChromeVisible(false)
            onChromeVisibilityChanged?(false)
            let dur = NSWorkspace.shared.accessibilityDisplayShouldReduceMotion ? 0 : 0.18
            NSAnimationContext.runAnimationGroup({ ctx in
                ctx.duration = dur
                chrome.animator().alphaValue = 0
                skipPillBottomConstraint?.animator().constant = -28
                nextUpBottomConstraint?.animator().constant = -28
                screenshotToastBottomConstraint?.animator().constant = -28
            }, completionHandler: { [weak self] in
                if let self, !self.chromeVisible {
                    self.chrome.isHidden = true
                    self.updateSubtitleClearance()
                }
            })
        }
        NSCursor.setHiddenUntilMouseMoves(true)
    }

    func poke(reveal: Bool = false) {
        guard reveal || chromeVisible else { return }
        cursorHideTimer?.invalidate()
        if !chromeVisible || chrome.isHidden || chrome.alphaValue < 0.99 {
            chromeVisible = true
            updateHUDTelemetryTimer()
            danmakuView.chromeVisible = true
            chrome.isHidden = false
            updateSubtitleClearance()
            chrome.interactive = true
            skipIntroPill.setChromeVisible(true)
            onChromeVisibilityChanged?(true)
            let dur = NSWorkspace.shared.accessibilityDisplayShouldReduceMotion ? 0 : 0.14
            NSAnimationContext.runAnimationGroup { ctx in
                ctx.duration = dur
                chrome.animator().alphaValue = 1
                skipPillBottomConstraint?.animator().constant = -114
                nextUpBottomConstraint?.animator().constant = -114
                screenshotToastBottomConstraint?.animator().constant = -114
            }
        }
        idleTimer?.invalidate()
        idleTimer = Timer.scheduledTimer(withTimeInterval: 2.6, repeats: false) { [weak self] _ in
            guard let self, !self.paused, !self.closed, self.errorCard.isHidden else { return }
            if !NSApp.isActive || self.isMenuTracking || self.seekBar.isDragging || !self.inspectorPanel.isHidden || self.pointerOverControls() {
                self.poke()
                return
            }
            self.hideChrome()
        }
    }

    func updateTopInset(_ v: CGFloat) { topInset = v }

    // MARK: 柔和淡出与异步安全销毁

    func close(immediate: Bool = false) {
        guard !closed else { return }
        report(["type": "closed", "pos": pos, "dur": dur, "ended": ended])
        closed = true
        seekHintTask?.cancel()
        thumbnailTask?.cancel()
        thumbnailer.invalidate()
        onWillClose?()
        setSleepPrevention(false)
        teardownRemoteMediaCommands()
        idleTimer?.invalidate(); cursorHideTimer?.invalidate(); statsTimer?.invalidate(); hudTelemetryTimer?.invalidate(); rightHoldTimer?.invalidate(); mouseHoldTimer?.invalidate()
        singleClickWork?.cancel(); singleClickWork = nil
        if let vw = volumeSaveWork {
            vw.cancel()
            volumeSaveWork = nil
            preferences.saveVolume(volume)
        }
        preferences.flush()
        backdropImage.sd_cancelCurrentImageLoad()
        NSCursor.setHiddenUntilMouseMoves(false)
        nextUpCard.cancel()
        skipIntroPill.hidePill()
        screenshotToast.hideNow()
        danmakuView.clearAllData()
        // 对照 NipaPlay-Reload：退场动画首帧立刻静音，彻底消灭 0.16s 淡出残余半拍尾音
        core.set("mute", "yes")
        core.set("pause", "yes")

        let finishTeardown = { [weak self] in
            guard let self else { return }
            self.core.destroyAsync()
            self.subDir.map { try? FileManager.default.removeItem(at: $0) }
            self.removeFromSuperview()
            self.onClosed?()
        }

        let reduce = NSWorkspace.shared.accessibilityDisplayShouldReduceMotion
        if immediate || reduce {
            finishTeardown()
        } else {
            NSAnimationContext.runAnimationGroup({ ctx in
                ctx.duration = 0.16
                self.animator().alphaValue = 0
            }, completionHandler: finishTeardown)
        }
    }
}

private final class PlayerMenuActionItem: NSMenuItem {
    private let handler: () -> Void
    init(title: String, handler: @escaping () -> Void) {
        self.handler = handler
        super.init(title: title, action: #selector(invoke), keyEquivalent: "")
        self.target = self
    }
    required init(coder: NSCoder) { fatalError() }
    @objc private func invoke() { handler() }
}

#if os(macOS)
import AppKit
#elseif os(iOS)
import UIKit
#endif
import Libmpv
import QuartzCore

// 影厅原生 Metal 播放内核（edde746/MPVKit 1.0.26：libmpv 0.41 + FFmpeg n8.0.1 + MoltenVK 1.4.1 + libplacebo 7.351 + libdovi 3.3.2）：
// - 彻底告别已弃用的 CAOpenGLLayer 与本机 Homebrew 外置依赖，App 自身完整封装所有运行库；
// - 走 vo=gpu-next + gpu-api=vulkan + gpu-context=moltenvk + VideoToolbox 零拷贝硬解；
// - 内置 context_moltenvk.m VOCTRL_CHECK_EVENTS -> VO_EVENT_RESIZE 补丁，全屏/缩窗时实时同步 swapchain 与视频/字幕目标矩形；
// - 原生支持 Anime4K v4.0.1 GLSL 着色器、macOS EDR HDR 透传与杜比视界 Profile 5/7/8 色调映射。

/// Anime4K v4.0.1 官方开源动漫实时超分预设（纯本地 GPU，零服务器转码）。
enum Anime4KPreset: String, CaseIterable {
    case off = "off"
    case modeAFast = "a_fast"
    case modeAHQ = "a_hq"
    case modeBHQ = "b_hq"
    case modeCHQ = "c_hq"

    var label: String {
        switch self {
        case .off: return "关"
        case .modeAFast: return "1080p 轻量锐化（Mode A）"
        case .modeAHQ: return "1080p 高质超分（Mode A HQ）"
        case .modeBHQ: return "老番 / 720p 柔化（Mode B）"
        case .modeCHQ: return "低清强降噪超分（Mode C）"
        }
    }

    var shortLabel: String {
        switch self {
        case .off: return "关"
        case .modeAFast: return "Mode A 轻量"
        case .modeAHQ: return "Mode A HQ"
        case .modeBHQ: return "Mode B 柔化"
        case .modeCHQ: return "Mode C 降噪"
        }
    }

    var shaderFiles: [String] {
        switch self {
        case .off: return []
        case .modeAFast:
            return ["Anime4K_Clamp_Highlights.glsl", "Anime4K_Restore_CNN_M.glsl", "Anime4K_Upscale_CNN_x2_M.glsl",
                    "Anime4K_AutoDownscalePre_x2.glsl", "Anime4K_AutoDownscalePre_x4.glsl", "Anime4K_Upscale_CNN_x2_S.glsl"]
        case .modeAHQ:
            return ["Anime4K_Clamp_Highlights.glsl", "Anime4K_Restore_CNN_VL.glsl", "Anime4K_Upscale_CNN_x2_VL.glsl",
                    "Anime4K_AutoDownscalePre_x2.glsl", "Anime4K_AutoDownscalePre_x4.glsl", "Anime4K_Upscale_CNN_x2_M.glsl"]
        case .modeBHQ:
            return ["Anime4K_Clamp_Highlights.glsl", "Anime4K_Restore_CNN_Soft_VL.glsl", "Anime4K_Upscale_CNN_x2_VL.glsl",
                    "Anime4K_AutoDownscalePre_x2.glsl", "Anime4K_AutoDownscalePre_x4.glsl", "Anime4K_Upscale_CNN_x2_M.glsl"]
        case .modeCHQ:
            return ["Anime4K_Clamp_Highlights.glsl", "Anime4K_Upscale_Denoise_CNN_x2_VL.glsl",
                    "Anime4K_AutoDownscalePre_x2.glsl", "Anime4K_AutoDownscalePre_x4.glsl", "Anime4K_Upscale_CNN_x2_M.glsl"]
        }
    }
}

/// 专用于 MoltenVK + libplacebo 的 Metal 渲染层（对齐 MPVKit / mpv#13651 两项核心保护）：
/// 1. 过滤 MoltenVK 偶发写入 1×1 drawableSize 引发的闪屏与画面锁死；
/// 2. 将 wantsExtendedDynamicRangeContent 异步切回主线程生效，避免跨线程死锁并真正点亮 macOS EDR。
final class MPVMetalLayer: CAMetalLayer {
    override var drawableSize: CGSize {
        get { super.drawableSize }
        set {
            if Int(newValue.width) > 1 && Int(newValue.height) > 1 {
                super.drawableSize = newValue
            }
        }
    }

    override var wantsExtendedDynamicRangeContent: Bool {
        get { super.wantsExtendedDynamicRangeContent }
        set {
            if Thread.isMainThread {
                super.wantsExtendedDynamicRangeContent = newValue
            } else {
                DispatchQueue.main.async { [weak self] in
                    self?.applyExtendedDynamicRange(newValue)
                }
            }
        }
    }

    private func applyExtendedDynamicRange(_ enabled: Bool) {
        super.wantsExtendedDynamicRangeContent = enabled
    }
}

#if os(macOS)
/// 承载 `MPVMetalLayer` 的原生视图：窗口缩放、全屏或跨屏切换 DPI 时即时无动画同步 drawableSize。
final class MPVMetalVideoView: NSView {
    let metalLayer = MPVMetalLayer()
    var onDrawableSizeChanged: ((CGSize) -> Void)?
    private var lastSyncedDrawableSize: CGSize = .zero

    override init(frame frameRect: NSRect) {
        super.init(frame: frameRect)
        metalLayer.framebufferOnly = true
        metalLayer.backgroundColor = NSColor.black.cgColor
        metalLayer.contentsScale = NSScreen.main?.backingScaleFactor ?? 2.0
        metalLayer.autoresizingMask = [.layerWidthSizable, .layerHeightSizable]
        // AppKit layer-hosting 视图必须先挂 layer 再开 wantsLayer，避免系统把 backing layer 重置
        layer = metalLayer
        wantsLayer = true
        layerContentsRedrawPolicy = .duringViewResize
        translatesAutoresizingMaskIntoConstraints = false
    }

    required init?(coder: NSCoder) { fatalError("不从 nib 建") }

    override func setFrameSize(_ newSize: NSSize) {
        super.setFrameSize(newSize)
        syncDrawableSize()
    }

    override func layout() {
        super.layout()
        syncDrawableSize()
    }

    override func viewDidMoveToWindow() {
        super.viewDidMoveToWindow()
        syncDrawableSize()
    }

    override func viewDidChangeBackingProperties() {
        super.viewDidChangeBackingProperties()
        syncDrawableSize()
    }

    func syncDrawableSize() {
        let scale = window?.backingScaleFactor ?? NSScreen.main?.backingScaleFactor ?? 2.0
        let size = bounds.size
        guard size.width > 1 && size.height > 1 else { return }
        let target = CGSize(
            width: max(2, round(size.width * scale)),
            height: max(2, round(size.height * scale))
        )
        CATransaction.begin()
        CATransaction.setDisableActions(true)
        if metalLayer.contentsScale != scale {
            metalLayer.contentsScale = scale
        }
        if metalLayer.frame != bounds {
            metalLayer.frame = bounds
        }
        if metalLayer.drawableSize != target {
            metalLayer.drawableSize = target
        }
        CATransaction.commit()
        if lastSyncedDrawableSize != target {
            lastSyncedDrawableSize = target
            onDrawableSizeChanged?(target)
        }
    }
}
#elseif os(iOS)
/// iOS 承载 `MPVMetalLayer` 的原生 UIView：旋转/安全区变化时无动画同步 MoltenVK swapchain drawableSize。
final class MPVMetalVideoView: UIView {
    override class var layerClass: AnyClass { MPVMetalLayer.self }
    var metalLayer: MPVMetalLayer { layer as! MPVMetalLayer }
    var onDrawableSizeChanged: ((CGSize) -> Void)?
    private var lastSyncedDrawableSize: CGSize = .zero

    override init(frame: CGRect) {
        super.init(frame: frame)
        backgroundColor = .black
        isOpaque = true
        metalLayer.framebufferOnly = true
        metalLayer.backgroundColor = UIColor.black.cgColor
        metalLayer.contentsScale = traitCollection.displayScale > 0 ? traitCollection.displayScale : 3.0
        translatesAutoresizingMaskIntoConstraints = false
    }

    required init?(coder: NSCoder) { fatalError("不从 nib 建") }

    override func layoutSubviews() {
        super.layoutSubviews()
        syncDrawableSize()
    }

    override func didMoveToWindow() {
        super.didMoveToWindow()
        syncDrawableSize()
    }

    func syncDrawableSize() {
        let scale = window?.windowScene?.screen.scale ?? (traitCollection.displayScale > 0 ? traitCollection.displayScale : 3.0)
        let size = bounds.size
        guard size.width > 1 && size.height > 1 else { return }
        let target = CGSize(
            width: max(2, round(size.width * scale)),
            height: max(2, round(size.height * scale))
        )
        CATransaction.begin()
        CATransaction.setDisableActions(true)
        if metalLayer.contentsScale != scale {
            metalLayer.contentsScale = scale
        }
        if metalLayer.drawableSize != target {
            metalLayer.drawableSize = target
        }
        CATransaction.commit()
        if lastSyncedDrawableSize != target {
            lastSyncedDrawableSize = target
            onDrawableSizeChanged?(target)
        }
    }
}
#endif

/// libmpv 实例（Metal `gpu-next` + MoltenVK + libplacebo）：放片、读状态、发命令，事件在主线程回调。
final class MPVCore {
    static let rendererName = "Metal (gpu-next · libplacebo)"

    /// Weak box retained by mpv's wakeup callback and released only AFTER `mpv_terminate_destroy`,
    /// eliminating any Use-After-Free race between mpv's background thread and `MPVCore.deinit`.
    private final class WakeupBox: @unchecked Sendable {
        weak var core: MPVCore?
        init(_ core: MPVCore) { self.core = core }
    }

    private var wakeupBoxOpaque: UnsafeMutableRawPointer?

    let stream = CinemaStream()
    private(set) var handle: OpaquePointer?
    /// 强持有传入 `wid` 的 CAMetalLayer，直到后台 `mpv_terminate_destroy` 彻底完成后才释放，杜绝悬垂指针崩溃。
    private var retainedLayer: CAMetalLayer?
    var onEvent: ((MPVCore, UnsafePointer<mpv_event>) -> Void)?

    init(metalLayer: CAMetalLayer? = nil) {
        handle = mpv_create()
        guard let h = handle else { return }

        if let metalLayer {
            self.retainedLayer = metalLayer
            var layerRef: CAMetalLayer = metalLayer
            mpv_set_option(h, "wid", MPV_FORMAT_INT64, &layerRef)
        }

        for (k, v) in [
            // 高画质预设（ewa_lanczossharp + 去色带）配合 Metal gpu-next / libplacebo 在 Apple Silicon 上满帧运行
            ("profile", "high-quality"),
            ("vo", metalLayer != nil ? "gpu-next" : "null"),
            ("gpu-api", "vulkan"),
            ("gpu-context", "moltenvk"),
            ("hwdec", "videotoolbox"),
            // 启用原生色彩空间透传与 libplacebo/libdovi 自动色调映射（HDR10 / HLG / 杜比视界 Profile 5/7/8）
            ("target-colorspace-hint", "yes"),
            ("tone-mapping", "auto"),
            ("icc-profile-auto", "no"),
            ("keep-open", "yes"),
            ("idle", "yes"),
            ("input-default-bindings", "no"),
            ("input-vo-keyboard", "no"),
            ("input-media-keys", "no"),
            ("osc", "no"),
            ("osd-level", "0"),
            ("terminal", "no"),
            ("ytdl", "no"),
            ("msg-level", "all=warn"),
            // 字幕：优先中文，显式指定 PingFang SC 防止日文系统语言下 CoreText 回退 Hiragino Sans 造成中日混拼字形
            ("slang", "chi,zho,chs,cht,zh,zh-cn,zh-tw,zh-hans,zh-hant,sc,tc"),
            ("sub-auto", "no"),
            ("sub-font", "PingFang SC"),
            ("sub-font-size", "46"),
            ("sub-border-size", "1.7"),
            ("sub-border-color", "#C8000000"),
            ("sub-shadow-offset", "1.5"),
            ("sub-shadow-color", "#8C000000"),
            ("sub-margin-y", "46"),
            ("sub-ass-override", "scale"),
            ("secondary-sub-pos", "8"),
            ("volume-max", "130"),
            // 网络：115 直链支持断流自动重连与双向大缓存
            ("network-timeout", "30"),
            ("cache", "yes"),
            ("demuxer-max-bytes", "400MiB"),
            ("demuxer-max-back-bytes", "150MiB"),
            ("demuxer-readahead-secs", "60"),
            ("stream-lavf-o", "reconnect=1,reconnect_streamed=1,reconnect_on_network_error=1,reconnect_delay_max=2,reconnect_max_retries=2"),
            ("user-agent", CinemaStream.agent),
        ] {
            let result = mpv_set_option_string(h, k, v)
            if result < 0 { NSLog("libmpv option %@ failed (%d)", k, result) }
        }
        if ProcessInfo.processInfo.environment["HAKONIWA_MPV_MUTE"] == "1" {
            mpv_set_option_string(h, "mute", "yes")
        }
        mpv_initialize(h)
        stream.register(h)

        for (name, fmt) in [
            ("time-pos", MPV_FORMAT_DOUBLE),
            ("duration", MPV_FORMAT_DOUBLE),
            ("pause", MPV_FORMAT_FLAG),
            ("eof-reached", MPV_FORMAT_FLAG),
            ("paused-for-cache", MPV_FORMAT_FLAG),
            ("demuxer-cache-time", MPV_FORMAT_DOUBLE),
            ("cache-speed", MPV_FORMAT_INT64),
            ("sid", MPV_FORMAT_STRING),
            ("aid", MPV_FORMAT_STRING),
            ("video-params/gamma", MPV_FORMAT_STRING),
            ("video-params/sig-peak", MPV_FORMAT_DOUBLE),
            ("mute", MPV_FORMAT_FLAG),
            ("volume", MPV_FORMAT_DOUBLE),
            ("speed", MPV_FORMAT_DOUBLE),
            ("chapter-list/count", MPV_FORMAT_INT64),
        ] {
            mpv_observe_property(h, 0, name, fmt)
        }

        let box = WakeupBox(self)
        let opaque = Unmanaged.passRetained(box).toOpaque()
        wakeupBoxOpaque = opaque
        mpv_set_wakeup_callback(h, { ctx in
            guard let ctx else { return }
            let box = Unmanaged<WakeupBox>.fromOpaque(ctx).takeUnretainedValue()
            DispatchQueue.main.async { box.core?.drain() }
        }, opaque)
    }

    private func drain() {
        while let h = handle {
            guard let ev = mpv_wait_event(h, 0) else { return }
            if ev.pointee.event_id == MPV_EVENT_NONE { return }
            onEvent?(self, ev)
        }
    }

    func command(_ args: [String]) {
        guard let h = handle else { return }
        var cargs: [UnsafePointer<CChar>?] = args.map { UnsafePointer(strdup($0)) }
        cargs.append(nil)
        defer { cargs.forEach { free(UnsafeMutablePointer(mutating: $0)) } }
        cargs.withUnsafeMutableBufferPointer { buf in _ = mpv_command(h, buf.baseAddress) }
    }

    /// 异步非阻塞命令（用于 seek / screenshot 等高频或耗时操作，杜绝主线程卡顿/彩球）。
    func commandAsync(_ args: [String]) {
        guard let h = handle else { return }
        var cargs: [UnsafePointer<CChar>?] = args.map { UnsafePointer(strdup($0)) }
        cargs.append(nil)
        defer { cargs.forEach { free(UnsafeMutablePointer(mutating: $0)) } }
        cargs.withUnsafeMutableBufferPointer { buf in _ = mpv_command_async(h, 0, buf.baseAddress) }
    }

    func set(_ name: String, _ value: String) {
        guard let h = handle else { return }
        mpv_set_property_string(h, name, value)
    }

    /// 异步设置字符串属性（用于音量、倍速、字幕位置等连续交互属性）。
    func setAsync(_ name: String, _ value: String) {
        guard let h = handle else { return }
        var cstr = UnsafePointer(strdup(value))
        defer { free(UnsafeMutablePointer(mutating: cstr)) }
        mpv_set_property_async(h, 0, name, MPV_FORMAT_STRING, &cstr)
    }

    /// 读取系统可用音频输出设备（扬声器 / AirPods / HDMI / 耳机等）。
    func audioDevices() -> [(name: String, description: String)] {
        guard let h = handle else { return [] }
        var node = mpv_node()
        guard mpv_get_property(h, "audio-device-list", MPV_FORMAT_NODE, &node) >= 0 else { return [] }
        defer { mpv_free_node_contents(&node) }
        guard node.format == MPV_FORMAT_NODE_ARRAY, let arr = node.u.list?.pointee else { return [] }
        var out: [(String, String)] = []
        for i in 0..<Int(arr.num) {
            let item = arr.values[i]
            guard item.format == MPV_FORMAT_NODE_MAP, let map = item.u.list?.pointee else { continue }
            var devName = "", devDesc = ""
            for j in 0..<Int(map.num) {
                guard let kPtr = map.keys?[j], let v = map.values?[j], v.format == MPV_FORMAT_STRING, let s = v.u.string else { continue }
                let k = String(cString: kPtr)
                if k == "name" { devName = String(cString: s) }
                else if k == "description" { devDesc = String(cString: s) }
            }
            if !devName.isEmpty {
                out.append((devName, devDesc.isEmpty ? devName : devDesc))
            }
        }
        return out
    }

    /// 非阻塞唤醒 mpv VO 线程执行 VOCTRL_CHECK_EVENTS，保证暂停状态下进出全屏或缩放窗口也能立刻重绘到新尺寸。
    func requestSurfaceResizeWakeup() {
        guard let h = handle else { return }
        mpv_get_property_async(h, 0, "window-id", MPV_FORMAT_INT64)
    }

    func string(_ name: String) -> String? {
        guard let h = handle, let c = mpv_get_property_string(h, name) else { return nil }
        defer { mpv_free(c) }
        return String(cString: c)
    }

    func double(_ name: String) -> Double? {
        guard let h = handle else { return nil }
        var v: Double = 0
        return mpv_get_property(h, name, MPV_FORMAT_DOUBLE, &v) >= 0 ? v : nil
    }

    func flag(_ name: String) -> Bool { string(name) == "yes" }

    /// 轨道列表（音轨、字幕），给菜单与双语字幕用。
    func tracks(_ type: String) -> [(id: String, label: String, lang: String, selected: Bool, external: Bool)] {
        let n = Int(string("track-list/count") ?? "0") ?? 0
        var out: [(String, String, String, Bool, Bool)] = []
        for i in 0..<n {
            guard string("track-list/\(i)/type") == type, let id = string("track-list/\(i)/id") else { continue }
            let title = string("track-list/\(i)/title") ?? ""
            let lang = string("track-list/\(i)/lang") ?? ""
            let codec = string("track-list/\(i)/codec") ?? ""
            let ext = string("track-list/\(i)/external") == "yes"
            var parts = [title, lang.uppercased(), codec.uppercased()].filter { !$0.isEmpty }
            if parts.isEmpty { parts = ["\(type == "audio" ? "音轨" : "字幕") \(id)"] }
            if ext { parts.append("外挂") }
            if type == "audio", let ch = string("track-list/\(i)/demux-channel-count") { parts.append("\(ch) 声道") }
            out.append((id, parts.joined(separator: " · "), lang.lowercased(), string("track-list/\(i)/selected") == "yes", ext))
        }
        return out
    }

    /// 片源自带章节列表（MKV Chapters：OP / 本篇 / ED 等）。
    func chapters() -> [(index: Int, title: String, time: Double)] {
        let n = Int(string("chapter-list/count") ?? "0") ?? 0
        guard n > 0 else { return [] }
        var out: [(Int, String, Double)] = []
        for i in 0..<n {
            let title = (string("chapter-list/\(i)/title") ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
            let time = double("chapter-list/\(i)/time") ?? 0
            out.append((i, title.isEmpty ? "章节 \(i + 1)" : title, max(0, time)))
        }
        return out.sorted { $0.2 < $1.2 }
    }

    struct MediaTelemetry: Equatable {
        let width: Int
        let height: Int
        let videoCodec: String
        let audioCodec: String
        let audioChannels: String
        let sampleRateKHz: Int?
        let fps: Double?
        let hwdec: String
        let gamma: String
        let primaries: String
        let videoBitrateBps: Double
        let audioBitrateBps: Double
        let networkSpeedBps: Double
        let cacheDurationSec: Double?
        let rate: Double
        let subDelay: Double
        let droppedFrames: Int
        let hdrOn: Bool

        var resolutionShort: String {
            if height >= 2000 || width >= 3600 { return "4K" }
            if height >= 1000 || width >= 1800 { return "1080p" }
            if height >= 700 || width >= 1200 { return "720p" }
            if width > 0 && height > 0 { return "\(height)p" }
            return ""
        }

        static func formatBitrate(_ bps: Double) -> String {
            guard bps > 1000 else { return "" }
            if bps >= 1_000_000 {
                return String(format: "%.1f Mbps", bps / 1_000_000)
            }
            return String(format: "%.0f kbps", bps / 1_000)
        }

        static func formatSpeed(_ bytesPerSec: Double) -> String {
            guard bytesPerSec >= 1024 else { return "" }
            if bytesPerSec >= 1024 * 1024 {
                return String(format: "%.1f MB/s", bytesPerSec / (1024 * 1024))
            }
            return String(format: "%.0f KB/s", bytesPerSec / 1024)
        }

        /// 单行紧凑实时指标（控制栏顶条直出：分辨率/编码 · 码率 · 实时网速 · 缓冲秒数）。
        var compactLine: String {
            var parts: [String] = []
            let codecTag = videoCodec == "-" ? "" : videoCodec.uppercased()
            let resCodec = [resolutionShort, codecTag, hdrOn ? "HDR" : ""].filter { !$0.isEmpty }.joined(separator: " ")
            if !resCodec.isEmpty { parts.append(resCodec) }
            let totalBitrate = videoBitrateBps + audioBitrateBps
            let brText = Self.formatBitrate(videoBitrateBps > 1000 ? videoBitrateBps : totalBitrate)
            if !brText.isEmpty { parts.append(brText) }
            let speedText = Self.formatSpeed(networkSpeedBps)
            if !speedText.isEmpty { parts.append("↓ \(speedText)") }
            if let cacheDurationSec, cacheDurationSec >= 0.5 {
                parts.append(String(format: "缓冲 %.0fs", cacheDurationSec))
            }
            return parts.joined(separator: " · ")
        }
    }

    func mediaTelemetry(hdrOn: Bool) -> MediaTelemetry {
        let w = Int(double("video-params/w") ?? 0)
        let h = Int(double("video-params/h") ?? 0)
        let vcodec = (string("video-codec") ?? "-").split(separator: " ").first.map(String.init) ?? "-"
        let fps = double("estimated-vf-fps")
        let hw = string("hwdec-current") ?? "软解"
        let gamma = string("video-params/gamma") ?? "srgb"
        let prim = string("video-params/primaries") ?? "-"
        let acodec = string("audio-codec-name") ?? "-"
        let ach = string("audio-params/channel-count") ?? "-"
        let sr = double("audio-params/samplerate").map { Int($0 / 1000) }
        let vbr = max(0, double("video-bitrate") ?? 0)
        let abr = max(0, double("audio-bitrate") ?? 0)
        let cacheDur = double("demuxer-cache-duration")
        let mpvSpeed = max(0, double("cache-speed") ?? 0)
        let readerSpeed = max(0, stream.current?.currentDownloadBytesPerSecond ?? 0)
        let netSpeed = max(readerSpeed, mpvSpeed)
        let rate = double("speed") ?? 1.0
        let sdelay = double("sub-delay") ?? 0
        let vdrop = Int(double("frame-drop-count") ?? 0) + Int(double("decoder-frame-drop-count") ?? 0)
        return MediaTelemetry(
            width: w,
            height: h,
            videoCodec: vcodec,
            audioCodec: acodec,
            audioChannels: ach,
            sampleRateKHz: sr,
            fps: fps,
            hwdec: hw,
            gamma: gamma,
            primaries: prim,
            videoBitrateBps: vbr,
            audioBitrateBps: abr,
            networkSpeedBps: netSpeed,
            cacheDurationSec: cacheDur,
            rate: rate,
            subDelay: sdelay,
            droppedFrames: vdrop,
            hdrOn: hdrOn
        )
    }

    /// 媒体信息面板用（按 I 显示）：分辨率、编码、码率、Metal/硬解、HDR/EDR、音轨、实时网速与缓存前瞻。
    func mediaStats(hdrOn: Bool) -> String {
        let t = mediaTelemetry(hdrOn: hdrOn)
        let dims = (t.width > 0 && t.height > 0) ? "\(t.width)×\(t.height)" : "-×-"
        let fpsStr = t.fps.map { String(format: "%.2f fps", $0) } ?? "-"
        let vbrStr = MediaTelemetry.formatBitrate(t.videoBitrateBps)
        let abrStr = MediaTelemetry.formatBitrate(t.audioBitrateBps)
        let srStr = t.sampleRateKHz.map { "\($0) kHz" } ?? ""
        let cacheDur = t.cacheDurationSec.map { String(format: "%.0fs", $0) } ?? "-"
        let speedStr = MediaTelemetry.formatSpeed(t.networkSpeedBps)
        let netDisplay = speedStr.isEmpty ? "空闲" : "↓ \(speedStr)"
        var videoLine = "视频  \(dims) · \(fpsStr) · \(t.videoCodec)"
        if !vbrStr.isEmpty { videoLine += " · \(vbrStr)" }
        videoLine += " · 丢帧 \(t.droppedFrames)"
        var audioParts = [t.audioCodec.uppercased(), "\(t.audioChannels)ch", srStr, abrStr].filter { !$0.isEmpty }
        if audioParts.isEmpty { audioParts = ["-"] }
        return [
            videoLine,
            "渲染  \(Self.rendererName) · \(t.hwdec) · \(t.hdrOn ? "HDR/EDR" : "SDR") (\(t.gamma)/\(t.primaries))",
            "音频  \(audioParts.joined(separator: " · "))",
            "网络  \(netDisplay) · 缓存前瞻 \(cacheDur)",
            String(format: "播放  %.2g× · 字幕偏移 %+.1fs", t.rate, t.subDelay),
        ].joined(separator: "\n")
    }

    /// 应用 Anime4K GLSL 实时超分着色器链（打包在 App Resources/Shaders 内，libplacebo 原生兼容）。
    @discardableResult
    func applyAnime4K(_ preset: Anime4KPreset) -> Bool {
        if preset == .off {
            set("glsl-shaders", "")
            return true
        }
        guard let dir = Bundle.main.resourceURL?.appendingPathComponent("Shaders") else { return false }
        let paths = preset.shaderFiles.map { dir.appendingPathComponent($0).path }
        guard paths.allSatisfy({ FileManager.default.fileExists(atPath: $0) }) else { return false }
        set("glsl-shaders", paths.joined(separator: ":"))
        return true
    }

    private static let destroyQueue = DispatchQueue(label: "org.hakoniwa.cinema.mpv-destroy", qos: .utility)

    func destroyAsync() {
        guard let h = handle else { return }
        handle = nil
        onEvent = nil
        let layerKeepAlive = retainedLayer
        retainedLayer = nil
        let boxPtr = wakeupBoxOpaque
        wakeupBoxOpaque = nil
        // IINA 销毁顺序不变量 + CAMetalLayer 存活护栏：先摘除回调，等 mpv 释放 MoltenVK surface 后再释放 layer 与 wakeupBox
        mpv_unobserve_property(h, 0)
        mpv_set_wakeup_callback(h, nil, nil)
        Self.destroyQueue.async { [stream] in
            withExtendedLifetime(stream) { mpv_terminate_destroy(h) }
            if let boxPtr {
                Unmanaged<WakeupBox>.fromOpaque(boxPtr).release()
            }
            _ = layerKeepAlive
        }
    }

    func destroy() {
        guard let h = handle else { return }
        handle = nil
        onEvent = nil
        let layerKeepAlive = retainedLayer
        retainedLayer = nil
        let boxPtr = wakeupBoxOpaque
        wakeupBoxOpaque = nil
        mpv_unobserve_property(h, 0)
        mpv_set_wakeup_callback(h, nil, nil)
        mpv_terminate_destroy(h)
        if let boxPtr {
            Unmanaged<WakeupBox>.fromOpaque(boxPtr).release()
        }
        _ = layerKeepAlive
    }

    deinit { destroyAsync() }
}

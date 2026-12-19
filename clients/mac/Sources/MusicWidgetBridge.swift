import AppKit
import Combine
import ImageIO
import WebKit
import WidgetKit

/// 主程序与 macOS 桌面小组件 / 控制中心控件 / 悬浮窗的音乐状态桥接：
/// 1. 接收网页 shim 上报的音乐状态，按需用当前登录态 Cookie 缓存 360px 封面到 App Group；
/// 2. 只在切歌、播放态变化、封面就绪、应用启停或大幅拖动进度时刷新 WidgetKit，守住系统刷新预算；
/// 3. 监听 Darwin 通知，毫秒级接住小组件/控制中心发来的播控指令并回交给网页执行；
/// 4. 通过 @Published 直接向箱庭原生菜单栏悬浮窗提供实时播放状态与封面图。
final class MusicWidgetBridge: ObservableObject {
    static let shared = MusicWidgetBridge()

    @Published private(set) var currentSnapshot: MusicWidgetSnapshot = .idle
    @Published private(set) var coverImage: NSImage? = nil

    var onCommand: ((MusicWidgetAction) -> Void)?

    private let store = MusicWidgetStore.shared
    private var lastSnapshot: MusicWidgetSnapshot = .idle {
        didSet {
            if Thread.isMainThread {
                currentSnapshot = lastSnapshot
            } else {
                let snap = lastSnapshot
                DispatchQueue.main.async { self.currentSnapshot = snap }
            }
        }
    }
    private var lastCommandID: String?
    private var activeCoverKey: String = ""
    private var coverTask: Task<Void, Never>?
    private var reloadWorkItem: DispatchWorkItem?
    private var darwinRegistered = false

    private init() {}

    func start() {
        registerDarwinObserver()
        var existing = store.loadSnapshot()
        existing.appRunning = true
        existing.isPlaying = false
        existing.updatedAt = Date()
        lastSnapshot = existing
        if existing.hasSong, let data = store.loadCoverData(filename: existing.coverFilename), let img = NSImage(data: data) {
            coverImage = img
        }
        store.saveSnapshot(existing)
        scheduleReload(immediate: true)
        consumeCommandIfAny()
    }

    func stop() {
        coverTask?.cancel()
        reloadWorkItem?.cancel()
        var snap = store.loadSnapshot()
        snap.currentTime = snap.estimatedCurrentTime()
        snap.isPlaying = false
        snap.appRunning = false
        snap.updatedAt = Date()
        store.saveSnapshot(snap)
        reloadWidgetsNow()
    }

    func handleWebMessage(_ raw: [String: Any], webView: WKWebView) {
        let title = (raw["title"] as? String ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        let artist = (raw["artist"] as? String ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        let album = (raw["album"] as? String ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        let lyric = (raw["lyric"] as? String ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        let coverSrc = (raw["cover"] as? String ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        let hasSong = (raw["hasSong"] as? Bool) ?? !title.isEmpty
        let isPlaying = hasSong && ((raw["playing"] as? Bool) ?? false)
        let canPrevious = (raw["canPrevious"] as? Bool) ?? true
        let canNext = (raw["canNext"] as? Bool) ?? true
        let currentTime = max(0, (raw["currentTime"] as? NSNumber)?.doubleValue ?? 0)
        let duration = max(0, (raw["duration"] as? NSNumber)?.doubleValue ?? 0)

        let prev = lastSnapshot
        let sameCover = !coverSrc.isEmpty && coverSrc == prev.coverKey && prev.coverFilename != nil
        var next = MusicWidgetSnapshot(
            title: hasSong ? title : "",
            artist: hasSong ? artist : "",
            album: hasSong ? album : "",
            lyricLine: hasSong ? lyric : "",
            isPlaying: isPlaying,
            hasSong: hasSong,
            canPrevious: canPrevious,
            canNext: canNext,
            currentTime: hasSong ? currentTime : 0,
            duration: hasSong ? duration : 0,
            coverKey: hasSong ? coverSrc : "",
            coverFilename: hasSong && sameCover ? prev.coverFilename : nil,
            appRunning: true,
            updatedAt: Date()
        )

        let trackChanged = prev.hasSong != next.hasSong
            || prev.title != next.title
            || prev.artist != next.artist
            || prev.coverKey != next.coverKey
        let playStateChanged = prev.isPlaying != next.isPlaying || !prev.appRunning
        let seekJumped = hasSong
            && abs(prev.estimatedCurrentTime() - next.currentTime) > 4.0
        let durationAppeared = prev.duration <= 1 && next.duration > 1

        if !hasSong {
            activeCoverKey = ""
            coverTask?.cancel()
            store.clearCoverData()
            coverImage = nil
        } else if !coverSrc.isEmpty && !sameCover && activeCoverKey != coverSrc {
            activeCoverKey = coverSrc
            fetchCover(urlString: coverSrc, webView: webView)
        } else if sameCover {
            next.coverFilename = prev.coverFilename
        }

        lastSnapshot = next
        store.saveSnapshot(next)

        if trackChanged || playStateChanged || seekJumped || durationAppeared {
            scheduleReload(immediate: trackChanged || playStateChanged)
        }
    }

    private func fetchCover(urlString: String, webView: WKWebView) {
        coverTask?.cancel()
        guard let url = resolveCoverURL(urlString) else { return }
        coverTask = Task { @MainActor [weak self, weak webView] in
            guard let self, let webView else { return }
            guard !Task.isCancelled, self.activeCoverKey == urlString else { return }
            let api = HakoniwaAPIClient.shared
            let isSameOrigin = api.isTrustedOrigin(url)
            if isSameOrigin {
                await api.syncCookies(from: webView)
            }
            guard !Task.isCancelled, self.activeCoverKey == urlString else { return }
            do {
                let data: Data
                let statusCode: Int
                if isSameOrigin, let req = api.makeRequest(url: url, method: "GET", timeout: 15) {
                    let (d, resp) = try await api.data(for: req)
                    data = d
                    statusCode = resp.statusCode
                } else {
                    // 第三方/跨源封面严禁携带箱庭 Cookie，严格走匿名会话且仅允许 HTTPS
                    guard url.scheme?.lowercased() == "https" else {
                        self.activeCoverKey = ""
                        return
                    }
                    let req = URLRequest(url: url, cachePolicy: .reloadIgnoringLocalCacheData, timeoutInterval: 15)
                    let (d, resp) = try await api.anonymousSession.data(for: req)
                    data = d
                    statusCode = (resp as? HTTPURLResponse)?.statusCode ?? 0
                }
                guard !Task.isCancelled, self.activeCoverKey == urlString else { return }
                guard statusCode == 200,
                      let jpeg = Self.downsampleToJPEG(data, maxPixel: 360) else {
                    self.activeCoverKey = ""
                    return
                }
                guard let filename = self.store.saveCoverData(jpeg) else {
                    self.activeCoverKey = ""
                    return
                }
                var latest = self.lastSnapshot
                guard latest.coverKey == urlString else { return }
                latest.coverFilename = filename
                latest.updatedAt = Date()
                self.coverImage = NSImage(data: jpeg)
                self.lastSnapshot = latest
                self.store.saveSnapshot(latest)
                self.scheduleReload(immediate: true)
            } catch {
                if self.activeCoverKey == urlString {
                    self.activeCoverKey = ""
                }
            }
        }
    }

    private func resolveCoverURL(_ raw: String) -> URL? {
        if raw.hasPrefix("https://") || raw.hasPrefix("http://") {
            return URL(string: raw)
        }
        return URL(string: raw, relativeTo: homeURL)?.absoluteURL
    }

    /// 封面压到 360px JPEG，控制在 ~25KB，保证 WidgetKit 扩展不超内存上限且零延迟渲染。
    static func downsampleToJPEG(_ data: Data, maxPixel: Int) -> Data? {
        let cfData = data as CFData
        guard let src = CGImageSourceCreateWithData(cfData, nil) else { return nil }
        let opts: [CFString: Any] = [
            kCGImageSourceCreateThumbnailFromImageAlways: true,
            kCGImageSourceShouldCacheImmediately: true,
            kCGImageSourceCreateThumbnailWithTransform: true,
            kCGImageSourceThumbnailMaxPixelSize: maxPixel,
        ]
        guard let cg = CGImageSourceCreateThumbnailAtIndex(src, 0, opts as CFDictionary) else { return nil }
        let rep = NSBitmapImageRep(cgImage: cg)
        return rep.representation(using: .jpeg, properties: [.compressionFactor: 0.84])
    }

    private func scheduleReload(immediate: Bool) {
        reloadWorkItem?.cancel()
        let item = DispatchWorkItem { [weak self] in
            self?.reloadWidgetsNow()
        }
        reloadWorkItem = item
        let delay: TimeInterval = immediate ? 0.12 : 0.45
        DispatchQueue.main.asyncAfter(deadline: .now() + delay, execute: item)
    }

    private func reloadWidgetsNow() {
        WidgetCenter.shared.reloadTimelines(ofKind: MusicWidgetConstants.widgetKind)
        if #available(macOS 26.0, *) {
            ControlCenter.shared.reloadAllControls()
        }
    }

    // MARK: Darwin 通知（小组件 → 主程序）

    private func registerDarwinObserver() {
        guard !darwinRegistered else { return }
        darwinRegistered = true
        let center = CFNotificationCenterGetDarwinNotifyCenter()
        let observer = Unmanaged.passUnretained(self).toOpaque()
        let name = CFNotificationName(MusicWidgetConstants.commandNotificationName as CFString)
        CFNotificationCenterAddObserver(
            center,
            observer,
            { _, observer, _, _, _ in
                guard let observer else { return }
                let bridge = Unmanaged<MusicWidgetBridge>.fromOpaque(observer).takeUnretainedValue()
                DispatchQueue.main.async { bridge.consumeCommandIfAny() }
            },
            name.rawValue,
            nil,
            .deliverImmediately
        )
    }

    func consumeCommandIfAny() {
        guard let cmd = store.consumePendingCommand() else { return }
        guard cmd.id != lastCommandID else { return }
        lastCommandID = cmd.id
        onCommand?(cmd.action)
    }

    /// 供主程序内部原生界面（如菜单栏悬浮窗）直接触发播控并立即乐观刷新播放态。
    func sendCommand(_ action: MusicWidgetAction) {
        if lastSnapshot.hasSong {
            var next = lastSnapshot
            let now = Date()
            let cur = next.estimatedCurrentTime(at: now)
            switch action {
            case .toggle:
                next.currentTime = cur
                next.isPlaying.toggle()
                next.updatedAt = now
                lastSnapshot = next
            case .play:
                next.currentTime = cur
                next.isPlaying = true
                next.updatedAt = now
                lastSnapshot = next
            case .pause:
                next.currentTime = cur
                next.isPlaying = false
                next.updatedAt = now
                lastSnapshot = next
            case .next, .previous:
                break
            }
        }
        onCommand?(action)
    }
}

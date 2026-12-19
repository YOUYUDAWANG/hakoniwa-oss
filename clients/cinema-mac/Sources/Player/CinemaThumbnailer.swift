import AppKit
import Foundation
import Libmpv

/// 进度条按需实时缩略图提取器（对标 IINA：独立轻量无头 libmpv 实例 + 关键帧秒跳 + `screenshot-raw` 零落盘解码）。
/// - 按 5 秒时间桶缓存至多 120 张 224×126 缩略图（约 10 MiB）；
/// - 串行后台队列运行，只解码最新悬停时间点（高速划过自动丢弃过期任务），绝不阻塞主播放线程。
final class CinemaThumbnailer: @unchecked Sendable {
    private let queue = DispatchQueue(label: "org.hakoniwa.cinema.thumbnailer", qos: .utility)
    private let cache: NSCache<NSNumber, NSImage> = {
        let c = NSCache<NSNumber, NSImage>()
        c.countLimit = 120
        return c
    }()
    private let lock = NSLock()
    private var currentURL: String = ""
    private var currentHeaderFields: String?
    private var latestRequestSeq: Int = 0
    private var handle: OpaquePointer?
    private var fileReady = false
    private var mainPlayerReady = false
    private var consecutiveLoadFailures = 0
    private var backoffUntil: TimeInterval = 0
    private var disabledForCurrentURL = false

    private static let bucketSeconds: Double = 5.0
    static let maxConsecutiveFailures = 3

    func setMainPlayerReady(_ ready: Bool) {
        lock.lock()
        mainPlayerReady = ready
        lock.unlock()
    }

    func prepare(url: String, httpHeaderFields: String? = nil) {
        let trimmed = url.trimmingCharacters(in: .whitespacesAndNewlines)
        let cleanHeaders = httpHeaderFields?.trimmingCharacters(in: .whitespacesAndNewlines)
        let normalizedHeaders = (cleanHeaders?.isEmpty == false) ? cleanHeaders : nil
        lock.lock()
        let changed = (currentURL != trimmed || currentHeaderFields != normalizedHeaders)
        currentURL = trimmed
        currentHeaderFields = normalizedHeaders
        latestRequestSeq += 1
        if changed {
            consecutiveLoadFailures = 0
            backoffUntil = 0
            disabledForCurrentURL = false
        }
        lock.unlock()

        guard changed else { return }
        cache.removeAllObjects()
        queue.async { [weak self] in
            self?.teardownOnQueue()
        }
    }

    /// 失败退避与熔断判定（纯数值，支持单测）：连续失败时指数退避 5s -> 15s，达上限后对当前失效链接熔断，绝不无限重建死实例。
    func shouldAttemptLoad(now: TimeInterval) -> Bool {
        lock.lock()
        defer { lock.unlock() }
        guard !disabledForCurrentURL else { return false }
        return now >= backoffUntil
    }

    func recordLoadFailure(now: TimeInterval) {
        lock.lock()
        defer { lock.unlock() }
        consecutiveLoadFailures += 1
        if consecutiveLoadFailures >= Self.maxConsecutiveFailures {
            disabledForCurrentURL = true
        } else {
            let delay: TimeInterval = consecutiveLoadFailures == 1 ? 5.0 : 15.0
            backoffUntil = now + delay
        }
    }

    func recordLoadSuccess() {
        lock.lock()
        defer { lock.unlock() }
        consecutiveLoadFailures = 0
        backoffUntil = 0
        disabledForCurrentURL = false
    }

    func cachedThumbnail(at seconds: Double) -> NSImage? {
        let bucket = Self.bucketKey(for: seconds)
        return cache.object(forKey: NSNumber(value: bucket))
    }

    func requestThumbnail(at seconds: Double, completion: @escaping @MainActor (Int, NSImage?) -> Void) {
        let bucket = Self.bucketKey(for: seconds)
        if let hit = cache.object(forKey: NSNumber(value: bucket)) {
            Task { @MainActor in completion(bucket, hit) }
            return
        }

        lock.lock()
        let ready = mainPlayerReady
        let url = currentURL
        let headers = currentHeaderFields
        let canLoad = !disabledForCurrentURL && ProcessInfo.processInfo.systemUptime >= backoffUntil
        if ready && canLoad {
            latestRequestSeq += 1
        }
        let seq = latestRequestSeq
        lock.unlock()

        // 主播放器尚未完成首帧起播，或当前链接处于失败退避/熔断期时，绝不额外建连抢占 115 并发名额
        guard ready, canLoad, !url.isEmpty, url.hasPrefix("http://") || url.hasPrefix("https://") || url.hasPrefix("file://") else {
            return
        }

        queue.async { [weak self] in
            guard let self else { return }
            guard self.isLatest(seq) else { return }
            guard self.ensureLoadedOnQueue(url: url, httpHeaderFields: headers, seq: seq) else { return }
            guard self.isLatest(seq) else { return }

            let targetSec = Double(bucket)
            let img = self.extractFrameOnQueue(at: targetSec, seq: seq)
            guard self.isLatest(seq), let img else { return }
            self.cache.setObject(img, forKey: NSNumber(value: bucket))
            Task { @MainActor in
                completion(bucket, img)
            }
        }
    }

    func invalidate() {
        lock.lock()
        currentURL = ""
        currentHeaderFields = nil
        mainPlayerReady = false
        consecutiveLoadFailures = 0
        backoffUntil = 0
        disabledForCurrentURL = false
        latestRequestSeq += 1
        lock.unlock()
        cache.removeAllObjects()
        queue.async { [weak self] in
            self?.teardownOnQueue()
        }
    }

    deinit {
        if let h = handle {
            mpv_terminate_destroy(h)
        }
    }

    static func bucketKey(for seconds: Double) -> Int {
        guard seconds.isFinite, seconds >= 0 else { return 0 }
        return Int((seconds / bucketSeconds).rounded()) * Int(bucketSeconds)
    }

    /// 校验 mpv `screenshot-raw` 返回的像素格式并映射到 CoreGraphics `CGBitmapInfo`，杜绝盲猜 BGRA 引发的红蓝通道反转。
    static func bitmapInfo(forPixelFormat format: String) -> CGBitmapInfo? {
        switch format.trimmingCharacters(in: .whitespacesAndNewlines).lowercased() {
        case "bgra", "bgr0":
            return CGBitmapInfo(rawValue: CGBitmapInfo.byteOrder32Little.rawValue | CGImageAlphaInfo.noneSkipFirst.rawValue)
        case "rgba", "rgb0":
            return CGBitmapInfo(rawValue: CGBitmapInfo.byteOrder32Big.rawValue | CGImageAlphaInfo.noneSkipLast.rawValue)
        case "argb", "0rgb":
            return CGBitmapInfo(rawValue: CGBitmapInfo.byteOrder32Big.rawValue | CGImageAlphaInfo.noneSkipFirst.rawValue)
        default:
            return nil
        }
    }

    private func isLatest(_ seq: Int) -> Bool {
        lock.lock()
        let ok = (seq == latestRequestSeq)
        lock.unlock()
        return ok
    }

    private func teardownOnQueue() {
        fileReady = false
        if let h = handle {
            mpv_terminate_destroy(h)
            handle = nil
        }
    }

    private func ensureLoadedOnQueue(url: String, httpHeaderFields: String?, seq: Int) -> Bool {
        if fileReady, handle != nil { return true }
        let now = ProcessInfo.processInfo.systemUptime
        guard shouldAttemptLoad(now: now) else { return false }
        teardownOnQueue()
        guard let h = mpv_create() else {
            recordLoadFailure(now: ProcessInfo.processInfo.systemUptime)
            return false
        }
        for (k, v) in [
            ("vo", "null"),
            ("ao", "null"),
            ("aid", "no"),
            ("sid", "no"),
            // 优先走安全硬件解码（VideoToolbox copy-back），无法硬解的编码自动回退，避免 4K HEVC/AV1 软解烧满 CPU
            ("hwdec", "auto-safe"),
            ("vd-lavc-fast", "yes"),
            ("vd-lavc-skiploopfilter", "all"),
            ("vd-lavc-skipframe", "nonref"),
            ("hr-seek", "no"),
            ("pause", "yes"),
            ("keep-open", "yes"),
            ("idle", "yes"),
            ("osc", "no"),
            ("osd-level", "0"),
            ("terminal", "no"),
            ("ytdl", "no"),
            ("msg-level", "all=no"),
            ("cache", "yes"),
            ("demuxer-max-bytes", "8MiB"),
            ("demuxer-max-back-bytes", "2MiB"),
            ("demuxer-readahead-secs", "2"),
            ("stream-lavf-o", "reconnect=0"),
            ("network-timeout", "8"),
            ("user-agent", CinemaStream.agent),
        ] {
            _ = mpv_set_option_string(h, k, v)
        }
        if let httpHeaderFields, !httpHeaderFields.isEmpty {
            _ = mpv_set_option_string(h, "http-header-fields", httpHeaderFields)
        }
        guard mpv_initialize(h) >= 0 else {
            mpv_terminate_destroy(h)
            recordLoadFailure(now: ProcessInfo.processInfo.systemUptime)
            return false
        }
        handle = h

        var cargs: [UnsafePointer<CChar>?] = ["loadfile", url, "replace"].map { UnsafePointer(strdup($0)) }
        cargs.append(nil)
        defer { cargs.forEach { free(UnsafeMutablePointer(mutating: $0)) } }
        let rc = cargs.withUnsafeMutableBufferPointer { buf in mpv_command(h, buf.baseAddress) }
        guard rc >= 0 else {
            teardownOnQueue()
            recordLoadFailure(now: ProcessInfo.processInfo.systemUptime)
            return false
        }

        let deadline = Date().addingTimeInterval(6.0)
        while Date() < deadline {
            if !isLatest(seq) { return false }
            guard let ev = mpv_wait_event(h, 0.15) else { break }
            switch ev.pointee.event_id {
            case MPV_EVENT_FILE_LOADED:
                fileReady = true
                recordLoadSuccess()
                return true
            case MPV_EVENT_END_FILE, MPV_EVENT_SHUTDOWN:
                teardownOnQueue()
                recordLoadFailure(now: ProcessInfo.processInfo.systemUptime)
                return false
            default:
                continue
            }
        }
        if !fileReady {
            teardownOnQueue()
            recordLoadFailure(now: ProcessInfo.processInfo.systemUptime)
        }
        return fileReady
    }

    private func extractFrameOnQueue(at seconds: Double, seq: Int) -> NSImage? {
        guard let h = handle, fileReady else { return nil }
        var seekArgs: [UnsafePointer<CChar>?] = ["seek", String(format: "%.1f", seconds), "absolute+keyframes"].map { UnsafePointer(strdup($0)) }
        seekArgs.append(nil)
        defer { seekArgs.forEach { free(UnsafeMutablePointer(mutating: $0)) } }
        _ = seekArgs.withUnsafeMutableBufferPointer { buf in mpv_command(h, buf.baseAddress) }

        // 等待本次关键帧 Seek 落地
        let seekDeadline = Date().addingTimeInterval(2.5)
        while Date() < seekDeadline {
            if !isLatest(seq) { return nil }
            guard let ev = mpv_wait_event(h, 0.08) else { break }
            if ev.pointee.event_id == MPV_EVENT_PLAYBACK_RESTART {
                break
            }
            if ev.pointee.event_id == MPV_EVENT_END_FILE {
                return nil
            }
        }
        guard isLatest(seq) else { return nil }

        // 零落盘抓帧：screenshot-raw video
        var cmdNodes = [
            mpv_node(u: mpv_node.__Unnamed_union_u(string: strdup("screenshot-raw")), format: MPV_FORMAT_STRING),
            mpv_node(u: mpv_node.__Unnamed_union_u(string: strdup("video")), format: MPV_FORMAT_STRING),
        ]
        defer {
            for n in cmdNodes { free(n.u.string) }
        }
        var result = mpv_node()
        let status: Int32 = cmdNodes.withUnsafeMutableBufferPointer { buf in
            var list = mpv_node_list(num: Int32(buf.count), values: buf.baseAddress, keys: nil)
            return withUnsafeMutablePointer(to: &list) { listPtr in
                var argsNode = mpv_node(u: mpv_node.__Unnamed_union_u(list: listPtr), format: MPV_FORMAT_NODE_ARRAY)
                return mpv_command_node(h, &argsNode, &result)
            }
        }
        guard status >= 0 else { return nil }
        defer { mpv_free_node_contents(&result) }
        guard result.format == MPV_FORMAT_NODE_MAP, let map = result.u.list?.pointee else { return nil }

        var w = 0, hPx = 0, stride = 0
        var pixelFormat = ""
        var bytesPtr: UnsafeMutableRawPointer?
        var byteLen = 0
        let count = Int(map.num)
        for i in 0..<count {
            guard let kPtr = map.keys?[i], let val = map.values?[i] else { continue }
            let key = String(cString: kPtr)
            switch key {
            case "w": if val.format == MPV_FORMAT_INT64 { w = Int(val.u.int64) }
            case "h": if val.format == MPV_FORMAT_INT64 { hPx = Int(val.u.int64) }
            case "stride": if val.format == MPV_FORMAT_INT64 { stride = Int(val.u.int64) }
            case "format":
                if val.format == MPV_FORMAT_STRING, let s = val.u.string {
                    pixelFormat = String(cString: s)
                }
            case "data":
                if val.format == MPV_FORMAT_BYTE_ARRAY, let ba = val.u.ba?.pointee {
                    bytesPtr = ba.data
                    byteLen = ba.size
                }
            default: break
            }
        }
        guard w > 8, hPx > 8, stride >= w * 4, let bytesPtr, byteLen >= stride * hPx,
              let bitmapInfo = Self.bitmapInfo(forPixelFormat: pixelFormat) else { return nil }
        let rawData = Data(bytes: bytesPtr, count: stride * hPx)
        guard let provider = CGDataProvider(data: rawData as CFData),
              let cs = CGColorSpace(name: CGColorSpace.sRGB) else { return nil }
        guard let fullCG = CGImage(
            width: w,
            height: hPx,
            bitsPerComponent: 8,
            bitsPerPixel: 32,
            bytesPerRow: stride,
            space: cs,
            bitmapInfo: bitmapInfo,
            provider: provider,
            decode: nil,
            shouldInterpolate: true,
            intent: .defaultIntent
        ) else { return nil }

        // 缩至 224pt 宽（Retina 448×252），控制缓存体积同时画面清晰
        let targetW = 320
        let targetH = max(120, Int((Double(targetW) * Double(hPx) / Double(w)).rounded()))
        guard let ctx = CGContext(
            data: nil,
            width: targetW,
            height: targetH,
            bitsPerComponent: 8,
            bytesPerRow: 0,
            space: cs,
            bitmapInfo: CGBitmapInfo.byteOrder32Little.rawValue | CGImageAlphaInfo.premultipliedFirst.rawValue
        ) else { return nil }
        ctx.interpolationQuality = .medium
        ctx.draw(fullCG, in: CGRect(x: 0, y: 0, width: targetW, height: targetH))
        guard let scaledCG = ctx.makeImage() else { return nil }
        return NSImage(cgImage: scaledCG, size: NSSize(width: 208, height: round(208.0 * Double(hPx) / Double(w))))
    }
}

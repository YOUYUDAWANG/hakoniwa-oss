#if os(macOS)
import AppKit
typealias CinemaPlatformView = NSView
private typealias CinemaPlatformColor = NSColor
private typealias CinemaPlatformFont = NSFont
#elseif os(iOS)
import UIKit
typealias CinemaPlatformView = UIView
private typealias CinemaPlatformColor = UIColor
private typealias CinemaPlatformFont = UIFont
#endif
import CoreFoundation
import QuartzCore

// 原生流畅弹幕层（吸收 animeko + NipaPlay-Reload 工程不变量）：
// 1. 物理防追尾（willClash）：每条泳道记录上一条弹幕的 (spawnTime, width, speed)，数学上杜绝长弹幕半路追尾短弹幕；
// 2. 1× 媒体时长提交 + rootLayer.speed 实时同步倍速/暂停/缓冲，在屏弹幕 100% 跟随倍速与长按 2.5× 永不跳帧；
// 3. Seek / 改配置瞬时回填（repopulate）：回扫过去 10 秒内在轨弹幕并以 timeOffset 直接铺满屏幕，零空屏等待；
// 4. 精细过滤（滚动/顶部/底部默认关/彩色纯白开关、疏中密安全间距、屏宽归一化匀速、繁→简、关键词与 /regex/ 屏蔽、换行刷屏清洗、动态字幕安全区）；
// 5. 纯本地弹幕空降报点片头推导（CinemaDanmakuIntroDetector）+ MKV 章节 OP/ED 启发式（CinemaChapterOpEdDetector）+ 进度条高能密度曲线（densityBuckets）。

struct CinemaIntroRange: Equatable {
    var start: Double
    var end: Double?
    var outro: Double?
    var source: String
}

struct CinemaDanmakuItem: Equatable {
    var t: Double
    var m: Int      // 1=滚动, 4=底端, 5=顶端
    var c: String   // #rrggbb
    var s: String
    var repeatCount: Int = 1
}

struct CinemaDanmakuCandidate {
    var sourceKey: String
    var sourceTag: String
    var title: String
    var danmakuCount: Int
    var duration: Int
}

enum CinemaDanmakuDensity: Int, CaseIterable {
    case sparse = 0
    case normal = 1
    case dense = 2

    var label: String {
        switch self {
        case .sparse: return "疏"
        case .normal: return "中"
        case .dense: return "密"
        }
    }

    /// 滚动弹幕泳道尾部安全间隔（pt）
    var safeGapPt: CGFloat {
        switch self {
        case .sparse: return 140
        case .normal: return 54
        case .dense: return 22
        }
    }
}

/// 弹幕过滤器（支持普通关键词与 `/pattern/` 预编译正则，忽略大小写）。
struct CinemaDanmakuFilter {
    let rawRules: [String]
    private let plainTerms: [String]
    private let regexes: [NSRegularExpression]

    init(rules: [String]) {
        var cleaned: [String] = []
        var seen = Set<String>()
        var plains: [String] = []
        var regs: [NSRegularExpression] = []

        for r in rules {
            let trimmed = r.trimmingCharacters(in: .whitespacesAndNewlines)
            guard !trimmed.isEmpty, !seen.contains(trimmed) else { continue }
            seen.insert(trimmed)
            cleaned.append(trimmed)
            if trimmed.count >= 2 && trimmed.hasPrefix("/") && trimmed.hasSuffix("/") {
                let pattern = String(trimmed.dropFirst().dropLast())
                if !pattern.isEmpty, let re = try? NSRegularExpression(pattern: pattern, options: [.caseInsensitive]) {
                    regs.append(re)
                }
            } else {
                plains.append(trimmed.lowercased())
            }
        }
        self.rawRules = cleaned
        self.plainTerms = plains
        self.regexes = regs
    }

    var isEmpty: Bool { plainTerms.isEmpty && regexes.isEmpty }

    func isBlocked(_ text: String) -> Bool {
        guard !isEmpty else { return false }
        let lower = text.lowercased()
        for term in plainTerms where lower.contains(term) {
            return true
        }
        if !regexes.isEmpty {
            let range = NSRange(text.startIndex..<text.endIndex, in: text)
            for re in regexes where re.firstMatch(in: text, options: [], range: range) != nil {
                return true
            }
        }
        return false
    }

    static func parseInput(_ raw: String) -> [String] {
        raw.split { $0 == "," || $0 == "，" || $0 == "\n" }
            .map { $0.trimmingCharacters(in: .whitespacesAndNewlines) }
            .filter { !$0.isEmpty }
    }
}

/// 纯物理滚动泳道碰撞数学（对照 animeko FloatingDanmakuTrack.willClash），便于单元测试直接核验。
struct CinemaScrollLaneState {
    var spawnTime: Double = -999
    var width: CGFloat = 0
    var speedPtPerSec: CGFloat = 1

    /// 判断新弹幕在 `now` 时刻以 `nextSpeed` 速度进入屏幕右边界（`screenWidth`）是否会与上一条追尾或间距不足。
    func willClash(now: Double, screenWidth: CGFloat, safeGap: CGFloat, nextSpeed: CGFloat) -> Bool {
        guard spawnTime > -900 else { return false }
        let elapsed = now - spawnTime
        if elapsed < 0 { return true }
        let prevLeft = screenWidth - CGFloat(elapsed) * speedPtPerSec
        let prevRight = prevLeft + width
        // 1) 上一条尾部尚未留出安全间距
        if prevRight + safeGap > screenWidth {
            return true
        }
        // 2) 如果上一条已经滚出屏幕，肯定不撞
        if prevRight <= 0 {
            return false
        }
        // 3) 后发速度更快时校验到达左边界前是否会追尾（animeko 核心不等式）
        if nextSpeed > speedPtPerSec {
            let prevTimeToExit = prevRight / max(speedPtPerSec, 1)
            let nextTimeToLeft = screenWidth / max(nextSpeed, 1)
            if prevTimeToExit > nextTimeToLeft - 0.12 {
                return true
            }
        }
        return false
    }
}

/// 纯本地弹幕空降报点片头推导（对照 NipaPlay-Reload DanmakuIntroDetector）：
/// 提取「空降/跳伞/跳至/跳到/空投 + MM:SS」主簇中位数，过滤小数倍速误判与开场 30s 内预告，并用着陆弹幕交叉确认。
enum CinemaDanmakuIntroDetector {
    private static let triggerRegex = try! NSRegularExpression(
        pattern: #"(?:空降|跳伞|跳至|跳到|空投|OP结束|片头结束|正片)[^\d]{0,8}(\d{1,2})\s*[:：\.．分]\s*(\d{2})"#,
        options: [.caseInsensitive]
    )
    private static let landingKeywords = ["空降成功", "着陆成功", "感谢指挥", "指挥官", "正片开始", "精准空降"]

    static func detect(items: [CinemaDanmakuItem], duration: Double) -> CinemaIntroRange? {
        guard items.count >= 25 else { return nil }
        let maxIntroEnd = duration > 120 ? min(360.0, duration * 0.35) : 360.0

        var targets: [(reportTime: Double, targetSec: Double)] = []
        var landingTimes: [Double] = []

        for item in items {
            let text = item.s
            if item.t >= 35, item.t <= maxIntroEnd + 20 {
                for kw in landingKeywords where text.contains(kw) {
                    landingTimes.append(item.t)
                    break
                }
            }
            // 只在前 4 分钟内的弹幕里寻找空降指挥报点，排除片尾预告
            guard item.t <= 240 else { continue }
            let ns = text as NSString
            let matches = triggerRegex.matches(in: text, options: [], range: NSRange(location: 0, length: ns.length))
            for m in matches where m.numberOfRanges >= 3 {
                let minStr = ns.substring(with: m.range(at: 1))
                let secStr = ns.substring(with: m.range(at: 2))
                guard let mm = Int(minStr), let ss = Int(secStr), mm <= 6, ss < 60 else { continue }
                let sec = Double(mm * 60 + ss)
                // 过滤开场 < 45s 的短片段与明显晚于合理片头的误报
                guard sec >= 45, sec <= maxIntroEnd else { continue }
                // 过滤类似 "1.5倍" 恰好写错位的情况
                if text.contains("倍速") || text.contains("倍") { continue }
                // 报点弹幕时间应早于目标空降点（或在其附近 20s 内）
                guard item.t <= sec + 20 else { continue }
                targets.append((item.t, sec))
            }
        }

        guard targets.count >= 2 else { return nil }

        // 找 ±6 秒容差内密度最高的主簇
        let sortedTargets = targets.map(\.targetSec).sorted()
        var bestCluster: [Double] = []
        for i in 0..<sortedTargets.count {
            let anchor = sortedTargets[i]
            let cluster = sortedTargets.filter { abs($0 - anchor) <= 6.0 }
            if cluster.count > bestCluster.count {
                bestCluster = cluster
            }
        }

        guard bestCluster.count >= 2 else { return nil }
        let medianEnd = bestCluster[bestCluster.count / 2]

        // 若只有 2 条指挥弹幕，需要着陆弹幕 ±15s 交叉确认以防误触发
        if bestCluster.count == 2 {
            let hasLandingConfirm = landingTimes.contains { abs($0 - medianEnd) <= 15.0 }
            guard hasLandingConfirm else { return nil }
        }

        // 推导片头起点：优先用指挥弹幕发声中位时间，限制在 [max(0, end-115), max(0, end-40)] 区间内，防开场早报点塌成 0s
        let supportingReports = targets
            .filter { abs($0.targetSec - medianEnd) <= 6.0 }
            .map(\.reportTime)
            .sorted()
        let rawStart: Double
        if let early = supportingReports.first, early >= 15, medianEnd - early >= 55, medianEnd - early <= 115 {
            rawStart = max(0, early - 3)
        } else {
            rawStart = max(0, medianEnd - 90)
        }
        guard medianEnd - rawStart >= 45 else { return nil }
        return CinemaIntroRange(start: rawStart, end: medianEnd, outro: nil, source: "danmaku")
    }
}

/// 零配置 MKV 章节 OP/ED 启发式识别（对照 animeko PlayerSkipOpEdState.OpEdLength）：
/// 结合章节名关键词与正片时长启发式（>20min 匹配 80..95s、10..20min 匹配 55..65s）。
enum CinemaChapterOpEdDetector {
    private static let opKeywords = ["opening", "intro", "片头", "主題歌", "主题曲"]
    private static let edKeywords = ["ending", "outro", "credits", "片尾", "ed"]

    static func detect(chapters: [(title: String, time: Double)], duration: Double) -> CinemaIntroRange? {
        guard duration > 300, chapters.count >= 2 else { return nil }
        let ordered = chapters.sorted { $0.time < $1.time }

        // 依据片长确定 OP/ED 合理时长范围（animeko 标定区间）
        let lenRange: ClosedRange<Double> = duration >= 1200 ? (78...98) : (duration >= 600 ? (52...68) : (40...95))

        var detectedStart: Double?
        var detectedEnd: Double?
        var detectedOutro: Double?

        for i in 0..<ordered.count {
            let ch = ordered[i]
            let nextTime = (i + 1 < ordered.count) ? ordered[i + 1].time : duration
            let segLen = nextTime - ch.time
            let lower = ch.title.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()

            let isNamedOP = lower == "op" || lower.hasPrefix("op ") || lower.hasSuffix(" op")
                || opKeywords.contains(where: { lower.contains($0) })
            let isNamedED = lower == "ed" || lower.hasPrefix("ed ") || lower.hasSuffix(" ed")
                || edKeywords.contains(where: { lower.contains($0) })

            // 片头仅出现在前 35%（通常前 8 分钟）
            if detectedEnd == nil, ch.time <= min(420, duration * 0.35), segLen >= 45, segLen <= 130 {
                if isNamedOP || lenRange.contains(segLen) {
                    detectedStart = ch.time
                    detectedEnd = nextTime
                    continue
                }
            }

            // 片尾仅出现在后 30%
            if detectedOutro == nil, ch.time >= duration * 0.68, segLen >= 45, segLen <= 140 {
                if isNamedED || lenRange.contains(segLen) {
                    detectedOutro = ch.time
                }
            }
        }

        if let s = detectedStart, let e = detectedEnd {
            return CinemaIntroRange(start: s, end: e, outro: detectedOutro, source: "chapter")
        }
        if let outro = detectedOutro {
            return CinemaIntroRange(start: 0, end: nil, outro: outro, source: "chapter")
        }
        return nil
    }
}

/// 繁→简转换（零第三方依赖，直接调用 macOS CoreFoundation ICU Transform）。
enum CinemaTextConverter {
    static func toSimplifiedChinese(_ text: String) -> String {
        let mutable = NSMutableString(string: text)
        CFStringTransform(mutable, nil, "Traditional-Simplified" as CFString, false)
        return mutable as String
    }
}

final class CinemaDanmakuView: CinemaPlatformView {
    var enabled: Bool = false {
        didSet {
            isHidden = !enabled
            if !enabled { clearScreen() }
        }
    }
    var opacityLevel: CGFloat = 0.82 {
        didSet {
            #if os(macOS)
            alphaValue = opacityLevel
            #else
            alpha = opacityLevel
            #endif
        }
    }
    var areaRatio: CGFloat = 0.50 { didSet { repopulateIfActive() } }          // 0.28 / 0.50 / 0.76
    var fontScale: CGFloat = 1.0 { didSet { bitmapCache.removeAll(); repopulateIfActive() } }
    var scrollSpeedScale: Double = 1.0 { didSet { repopulateIfActive() } }    // 0.8 / 1.0 / 1.25
    var density: CinemaDanmakuDensity = .normal { didSet { repopulateIfActive() } }
    var showScroll: Bool = true { didSet { repopulateIfActive() } }
    var showTop: Bool = true { didSet { repopulateIfActive() } }
    /// 对照 animeko 4.4+：默认关闭底端弹幕，避免压住中文字幕。
    var showBottom: Bool = false { didSet { repopulateIfActive() } }
    var allowColor: Bool = true { didSet { bitmapCache.removeAll(); repopulateIfActive() } }
    var convertToSimplified: Bool = false { didSet { rebuildMergedItemsAndRepopulate() } }
    var subtitleScale: Double = 1.0 { didSet { if showBottom { repopulateIfActive() } } }
    var chromeVisible: Bool = false
    private var lastLayoutSize: CGSize = .zero
    private var resizeResetWork: DispatchWorkItem?
    var timeOffset: Double = 0 { didSet { repopulateIfActive() } }            // 正值=弹幕延后，负值=弹幕提前
    var blockRules: [String] = [] {
        didSet {
            filter = CinemaDanmakuFilter(rules: blockRules)
            rebuildMergedItemsAndRepopulate()
        }
    }

    private(set) var rawItems: [CinemaDanmakuItem] = []
    private(set) var filteredCount: Int = 0
    private var filter = CinemaDanmakuFilter(rules: [])
    private var mergedItems: [CinemaDanmakuItem] = []
    private var cursor: Int = 0
    private var lastMediaTime: Double = -1
    private var isPaused: Bool = false
    private var isBuffering: Bool = false
    private var playbackSpeed: Double = 1.0
    private var appliedLayerSpeed: Float = 1.0

    // 全部使用媒体时间（秒）记录泳道状态，配合 rootLayer.speed 实时同步倍速与暂停
    private var scrollLanes: [CinemaScrollLaneState] = Array(repeating: CinemaScrollLaneState(), count: 22)
    private var topLaneFreeMedia: [Double] = Array(repeating: -999, count: 6)
    private var bottomLaneFreeMedia: [Double] = Array(repeating: -999, count: 4)
    private var bitmapCache: [String: (CGImage, CGSize)] = [:]

    #if os(macOS)
    override var isFlipped: Bool { true }
    override var acceptsFirstResponder: Bool { false }
    override func hitTest(_ point: NSPoint) -> NSView? { nil }

    override init(frame: NSRect) {
        super.init(frame: frame)
        wantsLayer = true
        layer?.masksToBounds = true
        alphaValue = opacityLevel
        isHidden = true
        translatesAutoresizingMaskIntoConstraints = false
    }
    #else
    override func hitTest(_ point: CGPoint, with event: UIEvent?) -> UIView? { nil }

    override init(frame: CGRect) {
        super.init(frame: frame)
        isUserInteractionEnabled = false
        backgroundColor = .clear
        layer.masksToBounds = true
        alpha = opacityLevel
        isHidden = true
        translatesAutoresizingMaskIntoConstraints = false
    }
    #endif
    required init?(coder: NSCoder) { fatalError() }

    private var danmakuRootLayer: CALayer? {
        #if os(macOS)
        return layer
        #else
        return layer
        #endif
    }

    func clearAllData() {
        rawItems = []
        mergedItems = []
        filteredCount = 0
        cursor = 0
        lastMediaTime = -1
        bitmapCache.removeAll()
        clearScreen()
    }

    func load(_ newItems: [CinemaDanmakuItem], at time: Double) {
        // 清洗换行刷屏符（对照 animeko DanmakuSanitizer）并按时间排序
        let cleaned = newItems.compactMap { item -> CinemaDanmakuItem? in
            let singleLine = item.s
                .replacingOccurrences(of: "\r\n", with: " ")
                .replacingOccurrences(of: "\n", with: " ")
                .replacingOccurrences(of: "\r", with: " ")
                .trimmingCharacters(in: .whitespacesAndNewlines)
            guard !singleLine.isEmpty else { return nil }
            var copy = item
            copy.s = singleLine
            return copy
        }.sorted { $0.t < $1.t }

        rawItems = cleaned
        rebuildMergedItems()
        bitmapCache.removeAll()
        reset(to: time)
    }

    private func rebuildMergedItems() {
        var kept: [CinemaDanmakuItem] = []
        kept.reserveCapacity(rawItems.count)
        var dropped = 0
        for item in rawItems {
            let txt = convertToSimplified ? CinemaTextConverter.toSimplifiedChinese(item.s) : item.s
            if filter.isBlocked(txt) || (!txt.isEmpty && txt != item.s && filter.isBlocked(item.s)) {
                dropped += 1
                continue
            }
            var copy = item
            copy.s = txt
            kept.append(copy)
        }
        filteredCount = dropped
        mergedItems = Self.coalesceRepeats(kept)
    }

    private func rebuildMergedItemsAndRepopulate() {
        guard !rawItems.isEmpty else { return }
        rebuildMergedItems()
        bitmapCache.removeAll()
        repopulateIfActive()
    }

    private func repopulateIfActive() {
        guard enabled, lastMediaTime >= 0 else { return }
        reset(to: lastMediaTime)
    }

    static func coalesceRepeats(_ sorted: [CinemaDanmakuItem]) -> [CinemaDanmakuItem] {
        guard !sorted.isEmpty else { return [] }
        var out: [CinemaDanmakuItem] = []
        out.reserveCapacity(sorted.count)
        for item in sorted {
            let norm = item.s.trimmingCharacters(in: .whitespacesAndNewlines)
            guard !norm.isEmpty else { continue }
            if let idx = out.indices.reversed().prefix(18).first(where: {
                item.t - out[$0].t <= 3.0 && out[$0].s == norm && out[$0].m == item.m
            }) {
                out[idx].repeatCount = min(99, out[idx].repeatCount + 1)
                continue
            }
            out.append(item)
        }
        return out
    }

    /// 计算全片弹幕高能密度曲线（供 SeekBar 绘制平滑波峰，纯本地 O(N) 无锁计算）。
    static func densityBuckets(items: [CinemaDanmakuItem], duration: Double, segments: Int = 120) -> [CGFloat] {
        guard duration > 10, items.count >= 15, segments >= 16 else { return [] }
        var counts = Array(repeating: 0.0, count: segments)
        for dm in items {
            guard dm.t >= 0, dm.t <= duration else { continue }
            let idx = min(segments - 1, max(0, Int((dm.t / duration) * Double(segments))))
            counts[idx] += 1.0
        }
        // 3 点移动平均柔化尖刺
        var smoothed = Array(repeating: 0.0, count: segments)
        for i in 0..<segments {
            let prev = i > 0 ? counts[i - 1] : counts[i]
            let next = i + 1 < segments ? counts[i + 1] : counts[i]
            smoothed[i] = (prev + counts[i] * 2.0 + next) / 4.0
        }
        guard let peak = smoothed.max(), peak > 0 else { return [] }
        return smoothed.map { CGFloat(min(1.0, $0 / peak)) }
    }

    func densityBuckets(duration: Double, segments: Int = 120) -> [CGFloat] {
        Self.densityBuckets(items: rawItems, duration: duration, segments: segments)
    }

    func clearScreen() {
        danmakuRootLayer?.sublayers?.forEach { $0.removeAllAnimations(); $0.removeFromSuperlayer() }
        scrollLanes = Array(repeating: CinemaScrollLaneState(), count: 22)
        topLaneFreeMedia = Array(repeating: -999, count: 6)
        bottomLaneFreeMedia = Array(repeating: -999, count: 4)
    }

    /// 清屏并回填过去 10 秒内在轨弹幕（对照 animeko repopulate：Seek / 改配置零空屏）。
    func reset(to mediaTime: Double) {
        clearScreen()
        guard mediaTime >= 0 else { return }
        lastMediaTime = mediaTime
        let effectiveTime = mediaTime - timeOffset
        guard enabled, !mergedItems.isEmpty, bounds.width > 160, bounds.height > 140 else {
            cursor = mergedItems.firstIndex(where: { $0.t >= effectiveTime - 0.15 }) ?? mergedItems.count
            return
        }

        // 回扫窗口：10 秒内仍在飞行的弹幕直接按已飞行偏移量放上屏幕
        let lookbackWindow: Double = 10.0
        let startIdx = mergedItems.firstIndex(where: { $0.t >= effectiveTime - lookbackWindow }) ?? mergedItems.count
        var i = startIdx
        let layout = currentLayoutMetrics()
        while i < mergedItems.count && mergedItems[i].t <= effectiveTime + 0.05 {
            let dm = mergedItems[i]
            i += 1
            let age = max(0, effectiveTime - dm.t)
            spawn(dm, mediaTime: mediaTime, elapsedMedia: age, layout: layout)
        }
        cursor = i
    }

    func setPaused(_ paused: Bool) {
        isPaused = paused
        syncLayerPlaybackClock()
    }

    func setBuffering(_ buffering: Bool) {
        isBuffering = buffering
        syncLayerPlaybackClock()
    }

    func setPlaybackSpeed(_ speed: Double) {
        let clamped = max(0.25, min(3.5, speed))
        guard abs(clamped - playbackSpeed) > 0.01 else { return }
        playbackSpeed = clamped
        syncLayerPlaybackClock()
    }

    /// 单一时钟同步：使用 CoreAnimation rootLayer.speed 实时跟随暂停、缓冲与任意倍速（含长按 2.5×），屏幕在飞弹幕 0 跳帧。
    private func syncLayerPlaybackClock() {
        guard let rootLayer = danmakuRootLayer else { return }
        let targetSpeed: Float = (isPaused || isBuffering) ? 0.0 : Float(playbackSpeed)
        guard abs(targetSpeed - appliedLayerSpeed) > 0.001 else { return }
        let nowLocal = rootLayer.convertTime(CACurrentMediaTime(), from: nil)
        rootLayer.timeOffset = nowLocal
        rootLayer.beginTime = CACurrentMediaTime()
        rootLayer.speed = targetSpeed
        appliedLayerSpeed = targetSpeed
    }

    private struct LayoutMetrics {
        let fontSize: CGFloat
        let laneH: CGFloat
        let topPad: CGFloat
        let bottomSafePad: CGFloat
        let maxScrollLanes: Int
        let widthSpeedFactor: Double
    }

    #if os(macOS)
    override func setFrameSize(_ newSize: NSSize) {
        super.setFrameSize(newSize)
        handleLayoutSizeChange(newSize)
    }
    #else
    override func layoutSubviews() {
        super.layoutSubviews()
        handleLayoutSizeChange(bounds.size)
    }
    #endif

    private func handleLayoutSizeChange(_ newSize: CGSize) {
        guard enabled, lastMediaTime >= 0, !mergedItems.isEmpty else {
            lastLayoutSize = newSize
            return
        }
        if abs(newSize.width - lastLayoutSize.width) > 24 || abs(newSize.height - lastLayoutSize.height) > 24 {
            lastLayoutSize = newSize
            resizeResetWork?.cancel()
            let work = DispatchWorkItem { [weak self] in
                guard let self, self.enabled, self.lastMediaTime >= 0 else { return }
                self.reset(to: self.lastMediaTime)
            }
            resizeResetWork = work
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.14, execute: work)
        }
    }

    private func currentLayoutMetrics() -> LayoutMetrics {
        let baseFont = max(18, min(31, round(bounds.height * 0.032))) * fontScale
        let laneH = ceil(baseFont * 1.42)
        let topPad: CGFloat = 54
        let usableH = max(laneH * 2, bounds.height * areaRatio - topPad)
        let maxScrollLanes = max(2, min(scrollLanes.count, Int(usableH / laneH)))
        // 动态字幕与底栏安全区：控制栏唤出或字幕放大时，底端弹幕自动抬升避让
        let chromePad: CGFloat = chromeVisible ? 54 : 0
        let bottomSafePad = 128 + chromePad + CGFloat(max(0, subtitleScale - 1.0)) * 58
        // 屏宽归一化系数（对照 NipaPlay-Reload：小窗与 2560pt 宽屏下保持相近视觉速度）
        let widthSpeedFactor = max(0.88, min(1.32, Double(bounds.width) / 1280.0))
        return LayoutMetrics(
            fontSize: baseFont,
            laneH: laneH,
            topPad: topPad,
            bottomSafePad: bottomSafePad,
            maxScrollLanes: maxScrollLanes,
            widthSpeedFactor: widthSpeedFactor
        )
    }

    func tick(time: Double, speed: Double) {
        setPlaybackSpeed(speed)
        guard enabled, !(isPaused || isBuffering), !mergedItems.isEmpty, bounds.width > 160, bounds.height > 140 else { return }
        if lastMediaTime < 0 || time < lastMediaTime - 0.8 || time > lastMediaTime + 2.8 {
            reset(to: time)
            return
        }
        lastMediaTime = time
        let effectiveTime = time - timeOffset
        let layout = currentLayoutMetrics()

        while cursor < mergedItems.count && mergedItems[cursor].t <= effectiveTime + 0.08 {
            let dm = mergedItems[cursor]
            cursor += 1
            if effectiveTime - dm.t > 1.6 { continue }
            spawn(dm, mediaTime: time, elapsedMedia: 0, layout: layout)
        }
    }

    private func spawn(
        _ dm: CinemaDanmakuItem,
        mediaTime: Double,
        elapsedMedia: Double,
        layout: LayoutMetrics
    ) {
        guard let rootLayer = danmakuRootLayer else { return }
        if dm.m == 5 && !showTop { return }
        if dm.m == 4 && !showBottom { return }
        if dm.m != 4 && dm.m != 5 && !showScroll { return }

        let displayStr = dm.repeatCount > 1 ? "\(dm.s) ×\(dm.repeatCount)" : dm.s
        let hexColor = allowColor ? dm.c : "#FFFFFF"
        #if os(macOS)
        let scale = window?.backingScaleFactor ?? 2.0
        #else
        let scale = window?.windowScene?.screen.scale ?? (traitCollection.displayScale > 0 ? traitCollection.displayScale : 3.0)
        #endif
        guard let (cgImg, ptSize) = renderedBitmap(text: displayStr, hex: hexColor, fontSize: layout.fontSize, scale: scale) else { return }

        let itemLayer = CALayer()
        itemLayer.contents = cgImg
        itemLayer.contentsScale = scale
        let layerNow = rootLayer.convertTime(CACurrentMediaTime(), from: nil)

        if dm.m == 5 || dm.m == 4 {
            let stayMedia: Double = 3.8
            guard elapsedMedia < stayMedia - 0.25 else { return }
            let isTop = dm.m == 5
            let maxFixed = isTop ? min(topLaneFreeMedia.count, layout.maxScrollLanes) : min(bottomLaneFreeMedia.count, max(2, layout.maxScrollLanes / 2))
            let spawnMedia = mediaTime - elapsedMedia
            guard let lane = (0..<maxFixed).first(where: {
                (isTop ? topLaneFreeMedia[$0] : bottomLaneFreeMedia[$0]) <= spawnMedia
            }) else { return }

            if isTop { topLaneFreeMedia[lane] = spawnMedia + stayMedia }
            else { bottomLaneFreeMedia[lane] = spawnMedia + stayMedia }

            let y = isTop
                ? (layout.topPad + CGFloat(lane) * layout.laneH)
                : (bounds.height - layout.bottomSafePad - CGFloat(lane + 1) * layout.laneH)
            guard y >= 24 && y + ptSize.height <= bounds.height - 20 else { return }
            itemLayer.frame = CGRect(x: round((bounds.width - ptSize.width) / 2), y: y, width: ptSize.width, height: ptSize.height)
            rootLayer.addSublayer(itemLayer)

            CATransaction.begin()
            CATransaction.setCompletionBlock { [weak itemLayer] in itemLayer?.removeFromSuperlayer() }
            let fade = CAKeyframeAnimation(keyPath: "opacity")
            fade.values = [1, 1, 0]
            fade.keyTimes = [0, 0.90, 1]
            fade.duration = stayMedia
            fade.beginTime = layerNow - elapsedMedia
            fade.isRemovedOnCompletion = false
            fade.fillMode = .forwards
            itemLayer.add(fade, forKey: "fixed")
            CATransaction.commit()
            return
        }

        // 滚动弹幕：按屏宽归一化 + 用户流速倍率（1× 媒体时长，真实播放速度由 rootLayer.speed 控制）
        let baseMediaDur = max(6.4, min(11.0, (7.6 + Double(ptSize.width) / 360.0) * layout.widthSpeedFactor))
        let mediaDur = baseMediaDur / max(0.6, min(1.6, scrollSpeedScale))
        guard elapsedMedia < mediaDur - 0.35 else { return }

        let totalDist = bounds.width + ptSize.width
        let speedPtPerSec = totalDist / CGFloat(max(0.5, mediaDur))
        let spawnMedia = mediaTime - elapsedMedia
        let safeGap = density.safeGapPt

        guard let lane = (0..<layout.maxScrollLanes).first(where: {
            !scrollLanes[$0].willClash(
                now: spawnMedia,
                screenWidth: bounds.width,
                safeGap: safeGap,
                nextSpeed: speedPtPerSec
            )
        }) else { return }

        scrollLanes[lane] = CinemaScrollLaneState(spawnTime: spawnMedia, width: ptSize.width, speedPtPerSec: speedPtPerSec)

        let y = layout.topPad + CGFloat(lane) * layout.laneH
        itemLayer.frame = CGRect(x: bounds.width, y: y, width: ptSize.width, height: ptSize.height)
        rootLayer.addSublayer(itemLayer)

        CATransaction.begin()
        CATransaction.setCompletionBlock { [weak itemLayer] in itemLayer?.removeFromSuperlayer() }
        let anim = CABasicAnimation(keyPath: "position.x")
        anim.fromValue = bounds.width + ptSize.width / 2
        anim.toValue = -ptSize.width / 2
        anim.duration = mediaDur
        anim.beginTime = layerNow - elapsedMedia
        anim.timingFunction = CAMediaTimingFunction(name: .linear)
        anim.isRemovedOnCompletion = false
        anim.fillMode = .forwards
        itemLayer.add(anim, forKey: "scroll")
        CATransaction.commit()
    }

    private func renderedBitmap(text: String, hex: String, fontSize: CGFloat, scale: CGFloat) -> (CGImage, CGSize)? {
        let key = "\(Int(fontSize))|\(Int((scale * 10).rounded()))|\(hex)|\(text)"
        if let hit = bitmapCache[key] { return hit }
        let font = CinemaPlatformFont(name: "PingFangSC-Semibold", size: fontSize) ?? .systemFont(ofSize: fontSize, weight: .semibold)
        let baseAttr: [NSAttributedString.Key: Any] = [.font: font]
        let rawSize = (text as NSString).size(withAttributes: baseAttr)
        let padX: CGFloat = 6, padY: CGFloat = 4
        let ptSize = CGSize(width: ceil(rawSize.width) + padX * 2, height: ceil(rawSize.height) + padY * 2)

        let shadow = NSShadow()
        shadow.shadowColor = CinemaPlatformColor(white: 0, alpha: 0.65)
        shadow.shadowOffset = CGSize(width: 0, height: -1)
        shadow.shadowBlurRadius = 2.0

        // 先画一圈实心黑描边，再画彩色/纯白实心字，确保亮底画面上依然干净锐利
        let strokeAttr: [NSAttributedString.Key: Any] = [
            .font: font,
            .strokeColor: CinemaPlatformColor(white: 0, alpha: 0.88),
            .strokeWidth: 3.2,
            .shadow: shadow,
        ]
        let fillAttr: [NSAttributedString.Key: Any] = [
            .font: font,
            .foregroundColor: platformColor(hex: hex),
        ]

        #if os(macOS)
        let pxW = max(1, Int(ptSize.width * scale)), pxH = max(1, Int(ptSize.height * scale))
        guard let cs = CGColorSpace(name: CGColorSpace.sRGB),
              let ctx = CGContext(data: nil, width: pxW, height: pxH, bitsPerComponent: 8, bytesPerRow: 0,
                                  space: cs, bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue) else { return nil }
        ctx.scaleBy(x: scale, y: scale)
        NSGraphicsContext.saveGraphicsState()
        NSGraphicsContext.current = NSGraphicsContext(cgContext: ctx, flipped: false)
        let drawPt = NSPoint(x: padX, y: padY)
        (text as NSString).draw(at: drawPt, withAttributes: strokeAttr)
        (text as NSString).draw(at: drawPt, withAttributes: fillAttr)
        NSGraphicsContext.restoreGraphicsState()
        guard let cg = ctx.makeImage() else { return nil }
        #else
        let format = UIGraphicsImageRendererFormat()
        format.scale = scale
        format.opaque = false
        let renderer = UIGraphicsImageRenderer(size: ptSize, format: format)
        let img = renderer.image { _ in
            let drawPt = CGPoint(x: padX, y: padY)
            (text as NSString).draw(at: drawPt, withAttributes: strokeAttr)
            (text as NSString).draw(at: drawPt, withAttributes: fillAttr)
        }
        guard let cg = img.cgImage else { return nil }
        #endif

        if bitmapCache.count > 240 {
            for dropKey in bitmapCache.keys.prefix(120) {
                bitmapCache.removeValue(forKey: dropKey)
            }
        }
        bitmapCache[key] = (cg, ptSize)
        return (cg, ptSize)
    }

    private func platformColor(hex: String) -> CinemaPlatformColor {
        let s = hex.trimmingCharacters(in: CharacterSet(charactersIn: "#"))
        guard s.count == 6, let val = UInt32(s, radix: 16) else { return .white }
        let r = CGFloat((val >> 16) & 0xFF) / 255
        let g = CGFloat((val >> 8) & 0xFF) / 255
        let b = CGFloat(val & 0xFF) / 255
        #if os(macOS)
        return NSColor(srgbRed: r, green: g, blue: b, alpha: 1)
        #else
        return UIColor(red: r, green: g, blue: b, alpha: 1)
        #endif
    }
}

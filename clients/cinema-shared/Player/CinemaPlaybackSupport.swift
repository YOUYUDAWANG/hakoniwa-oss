import Foundation

/// 播放断流 / EOF 统一裁决动作（Mac 与 iOS 共用，防止断流误判完播抹掉断点）。
enum CinemaEOFDecision: Equatable {
    case fallbackDirect
    case renewFreshStream
    case showStreamError
    case markCompleted
}

/// 跨端共享的音轨候选项（解耦 libmpv 便于单测原声锁定策略）。
struct CinemaAudioTrackCandidate: Equatable {
    let id: String
    let label: String
    let lang: String
    let selected: Bool
}

/// 跨端共享的播放保护策略与纯函数工具（可直接单测）。
enum CinemaPlaybackPolicy {
    static let doneShareThreshold: Double = 0.92

    /// 将后端推导的原声语种（ISO-639-1 / yue）映射为 mpv `alang` 列表，开播首帧即锁定原声。
    static func mpvAudioLangPriority(for originalLanguage: String?) -> String {
        let code = (originalLanguage ?? "").trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        switch code {
        case "en": return "eng,en"
        case "ja": return "jpn,ja"
        case "yue": return "yue,chi,zho,zh"
        case "zh": return "cmn,chi,zho,zh"
        case "ko": return "kor,ko"
        case "fr": return "fre,fra,fr"
        case "de": return "ger,deu,de"
        case "it": return "ita,it"
        case "es": return "spa,es"
        case "ru": return "rus,ru"
        case "sv": return "swe,sv"
        case "da": return "dan,da"
        case "no": return "nor,nob,nno,no"
        case "pl": return "pol,pl"
        case "fa": return "per,fas,fa"
        case "hi": return "hin,hi"
        case "th": return "tha,th"
        case "pt": return "por,pt"
        case "nl": return "dut,nld,nl"
        case "tr": return "tur,tr"
        case "ar": return "ara,ar"
        default: return ""
        }
    }

    private static let commentaryMarkers: [String] = [
        "commentary", "director", "导评", "评论", "解说", "幕后",
        "audio description", "descriptive", "视觉描述", "(ad)", " ad "
    ]

    private static let dubMarkers: [String] = [
        "国配", "国语", "國語", "中配", "台配", "港配", "上译", "京译", "长译", "六区", "公映",
        "dub", "дубляж", "перевод", "озвуч", "mvo", "dvo", "avo"
    ]

    private static func isCommentaryTrack(_ track: CinemaAudioTrackCandidate) -> Bool {
        let low = " \(track.label.lowercased()) "
        return commentaryMarkers.contains { low.contains($0) }
    }

    private static func isNonOriginalDubTrack(_ track: CinemaAudioTrackCandidate, originalCode: String) -> Bool {
        guard originalCode != "zh" && originalCode != "yue" && originalCode != "ru" else { return false }
        let low = " \(track.label.lowercased()) "
        return dubMarkers.contains { low.contains($0) }
    }

    private static func isCantoneseTrack(_ track: CinemaAudioTrackCandidate) -> Bool {
        let lang = track.lang.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        if lang == "yue" || lang == "zh-hk" || lang == "cantonese" { return true }
        let low = track.label.lowercased()
        return low.contains("cantonese") || low.contains("粤语") || low.contains("粵語") || low.contains("粤配") || low.contains("yue")
    }

    private static func isMandarinTrack(_ track: CinemaAudioTrackCandidate) -> Bool {
        let lang = track.lang.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        if lang == "cmn" || lang == "zh-cn" || lang == "zh-tw" || lang == "mandarin" { return true }
        let low = track.label.lowercased()
        return low.contains("mandarin") || low.contains("国语") || low.contains("國語") || low.contains("普通话") || low.contains("国配") || low.contains("cmn")
    }

    private static func trackMatchesLanguage(_ track: CinemaAudioTrackCandidate, code: String) -> Bool {
        let normLang = track.lang.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        let baseLang = normLang.split(separator: "-").first.map(String.init) ?? normLang
        let lowLabel = track.label.lowercased()
        let tokens = Set(lowLabel.components(separatedBy: CharacterSet.alphanumerics.inverted).filter { !$0.isEmpty })

        let langCodes: Set<String>
        let labelKeywords: [String]
        let labelTokens: Set<String>
        switch code {
        case "en":
            langCodes = ["en", "eng"]
            labelKeywords = ["english", "英语", "英文", "美音", "英音"]
            labelTokens = ["en", "eng"]
        case "ja":
            langCodes = ["ja", "jpn"]
            labelKeywords = ["japanese", "日语", "日文", "日配"]
            labelTokens = ["ja", "jpn"]
        case "yue":
            langCodes = ["yue", "zh", "chi", "zho"]
            labelKeywords = ["cantonese", "粤语", "粵語", "chinese", "中文", "国语", "國語", "普通话"]
            labelTokens = ["yue", "zh", "chi", "zho", "cmn"]
        case "zh":
            langCodes = ["zh", "chi", "zho", "cmn", "chs", "cht"]
            labelKeywords = ["chinese", "mandarin", "国语", "國語", "普通话", "中文"]
            labelTokens = ["zh", "chi", "zho", "cmn", "chs", "cht"]
        case "ko":
            langCodes = ["ko", "kor"]
            labelKeywords = ["korean", "韩语", "韓語", "朝鲜语"]
            labelTokens = ["ko", "kor"]
        case "fr":
            langCodes = ["fr", "fre", "fra"]
            labelKeywords = ["french", "français", "法语"]
            labelTokens = ["fr", "fre", "fra"]
        case "de":
            langCodes = ["de", "ger", "deu"]
            labelKeywords = ["german", "deutsch", "德语"]
            labelTokens = ["de", "ger", "deu"]
        case "it":
            langCodes = ["it", "ita"]
            labelKeywords = ["italian", "italiano", "意大利语"]
            labelTokens = ["it", "ita"]
        case "es":
            langCodes = ["es", "spa"]
            labelKeywords = ["spanish", "español", "西班牙语"]
            labelTokens = ["es", "spa"]
        case "ru":
            langCodes = ["ru", "rus"]
            labelKeywords = ["russian", "русский", "俄语"]
            labelTokens = ["ru", "rus"]
        case "sv":
            langCodes = ["sv", "swe"]
            labelKeywords = ["swedish", "svenska", "瑞典语"]
            labelTokens = ["sv", "swe"]
        case "da":
            langCodes = ["da", "dan"]
            labelKeywords = ["danish", "dansk", "丹麦语"]
            labelTokens = ["da", "dan"]
        case "no":
            langCodes = ["no", "nor", "nob", "nno"]
            labelKeywords = ["norwegian", "norsk", "挪威语"]
            labelTokens = ["no", "nor", "nob", "nno"]
        case "pl":
            langCodes = ["pl", "pol"]
            labelKeywords = ["polish", "polski", "波兰语"]
            labelTokens = ["pl", "pol"]
        case "fa":
            langCodes = ["fa", "per", "fas"]
            labelKeywords = ["persian", "farsi", "波斯语"]
            labelTokens = ["fa", "per", "fas"]
        case "hi":
            langCodes = ["hi", "hin"]
            labelKeywords = ["hindi", "印地语"]
            labelTokens = ["hi", "hin"]
        case "th":
            langCodes = ["th", "tha"]
            labelKeywords = ["thai", "泰语"]
            labelTokens = ["th", "tha"]
        case "pt":
            langCodes = ["pt", "por"]
            labelKeywords = ["portuguese", "português", "葡萄牙语"]
            labelTokens = ["pt", "por"]
        case "nl":
            langCodes = ["nl", "dut", "nld"]
            labelKeywords = ["dutch", "nederlands", "荷兰语"]
            labelTokens = ["nl", "dut", "nld"]
        case "tr":
            langCodes = ["tr", "tur"]
            labelKeywords = ["turkish", "türkçe", "土耳其语"]
            labelTokens = ["tr", "tur"]
        case "ar":
            langCodes = ["ar", "ara"]
            labelKeywords = ["arabic", "阿拉伯语"]
            labelTokens = ["ar", "ara"]
        default:
            return baseLang == code
        }

        if langCodes.contains(normLang) || langCodes.contains(baseLang) {
            return true
        }
        if labelKeywords.contains(where: { lowLabel.contains($0) }) {
            return true
        }
        return !tokens.isDisjoint(with: labelTokens)
    }

    private static func audioQualityScore(_ track: CinemaAudioTrackCandidate, originalCode: String) -> Int {
        let low = track.label.lowercased()
        var score = 0
        if low.contains("truehd") || low.contains("atmos") || low.contains("dts-hd") || low.contains("dtshd")
            || low.contains("flac") || low.contains("pcm") || low.contains("mlp") {
            score += 40
        } else if low.contains("eac3") || low.contains("ec-3") || low.contains("ddp") || low.contains("dts") || low.contains("ac3") {
            score += 15
        }
        if low.contains("8 声道") || low.contains("7.1") {
            score += 25
        } else if low.contains("6 声道") || low.contains("5.1") {
            score += 20
        }
        if low.contains("original") || low.contains("原声") || low.contains("原音") {
            score += 15
        }
        if originalCode == "yue" {
            if isCantoneseTrack(track) { score += 60 }
            else if isMandarinTrack(track) { score -= 20 }
        } else if originalCode == "zh" {
            if isMandarinTrack(track) { score += 30 }
            else if isCantoneseTrack(track) { score -= 20 }
        }
        return score
    }

    /// 无显式本剧音轨偏好时，始终自动锁定原声音轨（避开 RuTor 俄配、DIY 国配与导演评论音轨），并在同语种内优先高规格无损/全景声主轨。
    static func preferredOriginalAudioTrack(
        tracks: [CinemaAudioTrackCandidate],
        originalLanguage: String?
    ) -> String? {
        guard tracks.count > 1 else { return nil }
        let code = (originalLanguage ?? "").trimmingCharacters(in: .whitespacesAndNewlines).lowercased()

        if !code.isEmpty {
            let langMatches = tracks.enumerated().filter { trackMatchesLanguage($0.element, code: code) }
            if !langMatches.isEmpty {
                let cleanMain = langMatches.filter {
                    !isCommentaryTrack($0.element) && !isNonOriginalDubTrack($0.element, originalCode: code)
                }
                let pool = cleanMain.isEmpty ? langMatches : cleanMain
                let best = pool.max { a, b in
                    let sa = audioQualityScore(a.element, originalCode: code)
                    let sb = audioQualityScore(b.element, originalCode: code)
                    if sa != sb { return sa < sb }
                    // 同等规格优先靠前的原盘主轨
                    return a.offset > b.offset
                }
                return best?.element.id
            }
        }

        // 未能判定原声语种时，至少避开默认落到导演评论音轨的情况
        if let current = tracks.first(where: \.selected), isCommentaryTrack(current) {
            let nonComm = tracks.enumerated().filter { !isCommentaryTrack($0.element) }
            let best = nonComm.max { a, b in
                let sa = audioQualityScore(a.element, originalCode: "")
                let sb = audioQualityScore(b.element, originalCode: "")
                if sa != sb { return sa < sb }
                return a.offset > b.offset
            }
            return best?.element.id
        }
        return nil
    }

    static func isCompleted(seconds: Double, duration: Double) -> Bool {
        guard duration.isFinite, seconds.isFinite, duration > 60 else { return false }
        return (seconds / duration) >= doneShareThreshold || seconds >= (duration - 45)
    }

    /// 收到 `eof-reached=1` 时的裁决：
    /// 一旦底层分片流 `didFail == true`，绝不允许返回 `.markCompleted`（避免抹掉断点、误标已看或倒计时切下集）。
    static func decideEOF(
        streamFailed: Bool,
        canFallbackDirect: Bool,
        canRenewFreshStream: Bool
    ) -> CinemaEOFDecision {
        guard streamFailed else { return .markCompleted }
        return decideEndFileError(
            canFallbackDirect: canFallbackDirect,
            canRenewFreshStream: canRenewFreshStream
        )
    }

    /// 收到 `MPV_EVENT_END_FILE(REASON_ERROR)` 时的降级重试阶梯：直连回退 -> 刷新 115 直链 -> 错误卡片。
    static func decideEndFileError(
        canFallbackDirect: Bool,
        canRenewFreshStream: Bool
    ) -> CinemaEOFDecision {
        if canFallbackDirect { return .fallbackDirect }
        if canRenewFreshStream { return .renewFreshStream }
        return .showStreamError
    }

    /// 识别中文字幕轨（覆盖 ISO-639-1/2、BCP-47、字幕组简繁/双语标签），防止外挂英文字幕误抢占已有内封中字。
    static func isChineseSubtitleTrack(lang: String, label: String) -> Bool {
        let normLang = lang.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        let chineseLangCodes: Set<String> = [
            "chi", "zho", "zh", "zh-cn", "zh-tw", "zh-hk", "zh-sg",
            "zh-hans", "zh-hant", "chs", "cht", "cmn", "sc", "tc"
        ]
        if chineseLangCodes.contains(normLang) || normLang.hasPrefix("zh-") || normLang.hasPrefix("zh_") {
            return true
        }
        let normLabel = label.lowercased()
        if normLabel.contains("中") || normLabel.contains("简") || normLabel.contains("繁")
            || normLabel.contains("双语") || normLabel.contains("國語") || normLabel.contains("国语")
            || normLabel.contains("粤语") || normLabel.contains("粵語") {
            return true
        }
        let tokens = normLabel.components(separatedBy: CharacterSet.alphanumerics.inverted).filter { !$0.isEmpty }
        let chineseLabelTokens: Set<String> = [
            "chi", "zho", "zh", "chs", "cht", "sc", "tc", "hans", "hant", "chinese", "mandarin", "cantonese"
        ]
        return tokens.contains(where: { chineseLabelTokens.contains($0) })
    }

    /// 解析当前影片应生效的 Anime4K 预设：仅按当前作品/剧集偏好生效，未配置时一律显式返回 `.off` 杜绝跨片粘连。
    static func resolvedAnime4KPreset(seriesPrefRaw: String?, localSeriesFallback: String?) -> Anime4KPreset {
        if let raw = seriesPrefRaw?.trimmingCharacters(in: .whitespacesAndNewlines),
           !raw.isEmpty,
           let preset = Anime4KPreset(rawValue: raw) {
            return preset
        }
        if let fallback = localSeriesFallback?.trimmingCharacters(in: .whitespacesAndNewlines),
           !fallback.isEmpty,
           let preset = Anime4KPreset(rawValue: fallback) {
            return preset
        }
        return .off
    }

    /// 安全编码单个 URL Path 段（严格编码 `/`, `?`, `#`, `&`, `=` 等保留字符）。
    static func escapePathSegment(_ raw: String) -> String {
        var allowed = CharacterSet.urlPathAllowed
        allowed.remove(charactersIn: "/?#&=%+")
        return raw.addingPercentEncoding(withAllowedCharacters: allowed) ?? raw
    }

    static func formatCacheBytes(_ bytes: Int64) -> String {
        guard bytes > 0 else { return "0 MB" }
        let gb = Double(bytes) / (1024 * 1024 * 1024)
        if gb >= 1.0 { return String(format: "%.2f GB", gb) }
        let mb = Double(bytes) / (1024 * 1024)
        return String(format: "%.0f MB", max(1, mb))
    }
}

/// 115 直链断流自愈重试预算：
/// - 切新片自动重置；
/// - 同一影片短时间内最多自动直连回退 1 次 + 刷新直链续期 1 次（防死循环）；
/// - 若已稳定连续播放满 `stabilityResetSeconds`（默认 60s），自动恢复续期预算，保证 2 小时电影中途直链过期两次也能无损自愈。
struct CinemaStreamRetryBudget {
    static let stabilityResetSeconds: TimeInterval = 60

    private(set) var currentItemID: String = ""
    private(set) var usedDirectFallback = false
    private(set) var usedFreshRenewal = false
    private var stablePlaybackSeconds: Double = 0

    mutating func beginSession(itemID: String) {
        if currentItemID != itemID {
            currentItemID = itemID
            usedFreshRenewal = false
        }
        usedDirectFallback = false
        stablePlaybackSeconds = 0
    }

    mutating func markPlaybackProgress(deltaSeconds: Double) {
        guard deltaSeconds > 0, deltaSeconds < 5 else { return }
        stablePlaybackSeconds += deltaSeconds
        if stablePlaybackSeconds >= Self.stabilityResetSeconds {
            usedDirectFallback = false
            usedFreshRenewal = false
        }
    }

    mutating func consumeDirectFallback() -> Bool {
        guard !usedDirectFallback else { return false }
        usedDirectFallback = true
        return true
    }

    mutating func consumeFreshRenewal() -> Bool {
        guard !usedFreshRenewal else { return false }
        usedFreshRenewal = true
        return true
    }

    mutating func reset() {
        currentItemID = ""
        usedDirectFallback = false
        usedFreshRenewal = false
        stablePlaybackSeconds = 0
    }
}

/// 失败进度本地持久化条目（断网、切后台中断或强制退出时绝不丢失观影断点）。
struct CinemaPendingProgressEntry: Codable, Equatable, Sendable {
    let server: String
    let itemID: String
    let seconds: Double
    let watched: Double
    let finished: Bool
    let watchID: String?
    let updatedAt: Date

    func requestBody() -> [String: Any] {
        var body: [String: Any] = [
            "id": itemID,
            "seconds": seconds,
            "watched": round(watched),
            "finished": finished,
        ]
        if let watchID, !watchID.isEmpty, (watched >= 30 || finished) {
            body["watch"] = watchID
        }
        return body
    }
}

/// 轻量级持久化待同步断点队列（按 server + itemID 去重保留最新一条，供 Mac 与 iOS 共享）。
final class CinemaPendingProgressStore: @unchecked Sendable {
    static let shared = CinemaPendingProgressStore()

    private let lock = NSLock()
    private let defaults: UserDefaults
    private let storageKey: String
    private static let maxEntries = 50
    private static let maxAge: TimeInterval = 7 * 86400

    init(defaults: UserDefaults = .standard, storageKey: String = "cinema.pendingProgress.v1") {
        self.defaults = defaults
        self.storageKey = storageKey
    }

    func enqueue(_ entry: CinemaPendingProgressEntry) {
        lock.lock()
        defer { lock.unlock() }
        var list = loadLocked()
        list.removeAll { $0.server == entry.server && $0.itemID == entry.itemID }
        list.append(entry)
        if list.count > Self.maxEntries {
            list = Array(list.sorted { $0.updatedAt < $1.updatedAt }.suffix(Self.maxEntries))
        }
        saveLocked(list)
    }

    func remove(server: String, itemID: String) {
        lock.lock()
        defer { lock.unlock() }
        var list = loadLocked()
        let before = list.count
        list.removeAll { $0.server == server && $0.itemID == itemID }
        if list.count != before {
            saveLocked(list)
        }
    }

    func entries(forServer server: String) -> [CinemaPendingProgressEntry] {
        lock.lock()
        defer { lock.unlock() }
        return loadLocked()
            .filter { $0.server == server }
            .sorted { $0.updatedAt < $1.updatedAt }
    }

    func clear(server: String) {
        lock.lock()
        defer { lock.unlock() }
        var list = loadLocked()
        list.removeAll { $0.server == server }
        saveLocked(list)
    }

    func flush(using client: CinemaClient, server: String) async -> Int {
        let pending = entries(forServer: server)
        guard !pending.isEmpty else { return 0 }
        var synced = 0
        for entry in pending {
            if Task.isCancelled { break }
            do {
                try await client.postVoid("api/cinema/progress", json: entry.requestBody())
                remove(server: server, itemID: entry.itemID)
                synced += 1
            } catch {
                // 保留其余待补传断点，等下次联网或恢复会话继续补发
                break
            }
        }
        return synced
    }

    private func loadLocked() -> [CinemaPendingProgressEntry] {
        guard let data = defaults.data(forKey: storageKey),
              let decoded = try? JSONDecoder().decode([CinemaPendingProgressEntry].self, from: data) else {
            return []
        }
        let cutoff = Date().addingTimeInterval(-Self.maxAge)
        return decoded.filter { $0.updatedAt >= cutoff }
    }

    private func saveLocked(_ entries: [CinemaPendingProgressEntry]) {
        if entries.isEmpty {
            defaults.removeObject(forKey: storageKey)
        } else if let data = try? JSONEncoder().encode(entries) {
            defaults.set(data, forKey: storageKey)
        }
    }
}

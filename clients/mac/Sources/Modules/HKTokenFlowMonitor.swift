import Foundation

struct HKTokenFlowSource: Equatable, Identifiable {
    let id: String
    let label: String
    let effectiveTokensPerSec: Double
    let todayTokens: Int64
    let todayCalls: Int
    let todayCostUSD: Double
}

struct HKQuotaSummary: Equatable, Identifiable {
    let id: String
    let label: String
    let accounts: Int
    let primaryPct: Double
    let primaryWindow: String
    let resetAtMs: Int64?
    let fiveHourPct: Double?
    let weeklyPct: Double?
}

struct HKNodeBriefMetrics: Equatable {
    let cpuPct: Double?
    let cpuTempC: Double?
    let load1m: Double?
    let gpuPct: Double?
    let gpuTempC: Double?
    let gpuMemMB: Double?
    let vramUsedGB: Double?
    let vramTotalGB: Double?
    let vramPct: Double?
    let memPct: Double?
    let memUsedGB: Double?
    let memTotalGB: Double?
    let swapUsedGB: Double?
    let memPressure: String?
    let diskPct: Double?
    let diskFreeGB: Double?
    let diskTotalGB: Double?
    let systemPowerW: Double?
    let netDownBps: Double?
    let netUpBps: Double?
    let sampleAgeSec: Int?
}

struct HKNodePulse: Equatable, Identifiable {
    let id: String
    let label: String
    let status: String      // "online" | "warn" | "offline"
    let ageSec: Int?
    let detail: String
    let metrics: HKNodeBriefMetrics?
    let servicesSummary: String

    init(
        id: String,
        label: String,
        status: String,
        ageSec: Int?,
        detail: String,
        metrics: HKNodeBriefMetrics? = nil,
        servicesSummary: String = ""
    ) {
        self.id = id
        self.label = label
        self.status = status
        self.ageSec = ageSec
        self.detail = detail
        self.metrics = metrics
        self.servicesSummary = servicesSummary
    }
}

struct HKHostVolume: Equatable, Identifiable {
    let name: String
    let mount: String
    let freeGB: Double
    let totalGB: Double
    let usedPct: Double
    var id: String { mount.isEmpty ? name : mount }
}

struct HKHostLLMStatus: Equatable {
    let name: String
    let online: Bool
    let busySlots: Int
    let totalSlots: Int
    let detail: String
}

struct HKHostHakoniwaStatus: Equatable {
    let healthy: Bool
    let okCount: Int
    let totalCount: Int
    let failed: [String]
}

struct HKHostKettuStatus: Equatable {
    let activeSessions: Int
    let workerOnline: Bool
    let detail: String
}

struct HKHostDetailSnapshot: Equatable {
    let available: Bool
    let online: Bool
    let nodeId: String
    let ageSec: Int?
    let sampleAgeSec: Int?
    let chip: String
    let hostname: String
    let localIP: String
    let netInterface: String

    let cpuPct: Double
    let cpuUserPct: Double
    let cpuSysPct: Double
    let cpuTempC: Double?
    let load1m: Double
    let load5m: Double

    let gpuPct: Double
    let gpuTempC: Double?
    let gpuMemMB: Double

    let memUsedGB: Double
    let memTotalGB: Double
    let memAppGB: Double
    let memWiredGB: Double
    let memCompressedGB: Double
    let swapUsedGB: Double
    let memPressure: String

    let diskReadBps: Double
    let diskWriteBps: Double
    let diskFreeGB: Double
    let diskTotalGB: Double
    let diskPct: Double
    let volumes: [HKHostVolume]

    let systemPowerW: Double?
    let fanRPMs: [Int]

    let netDownBps: Double
    let netUpBps: Double
    let downHistory: [Double]
    let upHistory: [Double]

    let llm: HKHostLLMStatus?
    let hakoniwa: HKHostHakoniwaStatus?
    let kettu: HKHostKettuStatus?
    let servicesSummary: String

    let topProcessesByCPU: [HKProcessSample]
    let topProcessesByMem: [HKProcessSample]
    let updatedAt: Date?

    static let empty = HKHostDetailSnapshot(
        available: false,
        online: false,
        nodeId: "studio",
        ageSec: nil,
        sampleAgeSec: nil,
        chip: "",
        hostname: "",
        localIP: "—",
        netInterface: "以太网",
        cpuPct: 0,
        cpuUserPct: 0,
        cpuSysPct: 0,
        cpuTempC: nil,
        load1m: 0,
        load5m: 0,
        gpuPct: 0,
        gpuTempC: nil,
        gpuMemMB: 0,
        memUsedGB: 0,
        memTotalGB: 0,
        memAppGB: 0,
        memWiredGB: 0,
        memCompressedGB: 0,
        swapUsedGB: 0,
        memPressure: "正常",
        diskReadBps: 0,
        diskWriteBps: 0,
        diskFreeGB: 0,
        diskTotalGB: 0,
        diskPct: 0,
        volumes: [],
        systemPowerW: nil,
        fanRPMs: [],
        netDownBps: 0,
        netUpBps: 0,
        downHistory: Array(repeating: 0, count: 60),
        upHistory: Array(repeating: 0, count: 60),
        llm: nil,
        hakoniwa: nil,
        kettu: nil,
        servicesSummary: "",
        topProcessesByCPU: [],
        topProcessesByMem: [],
        updatedAt: nil
    )
}

struct HKTokenFlowSnapshot: Equatable {
    let available: Bool
    let windowSeconds: Double
    let effectiveTokensPerSec: Double   // 近 30s 活跃输出流速（按解码区间并集，单路对齐 Magpie，多路并发叠加；冷却期回落 60s 吞吐）
    let effectiveTokensPerMin: Double   // 折合每分钟输出流速
    let decodeTokensPerSec: Double      // 近 60s 单路纯模型解码均速（对齐 Magpie tok/s）
    let throughputTokensPerSec: Double  // 近 30s/60s 净输出吞吐（含首字等待与空档）
    let activeStreams: Int              // 近窗口内活跃并发流数
    let totalTokensPerSec: Double       // 含输入与 cache_read / cache_write 的总流速（tok/s）
    let windowEffectiveTokens: Int64    // 近 1 分钟输出 tokens
    let windowTotalTokens: Int64        // 近 1 分钟总 tokens（含缓存）
    let windowRequests: Int             // 近 1 分钟请求数
    let windowCostUSD: Double
    let todayTotalTokens: Int64         // 今日累计总 tokens（含缓存）
    let todayRequests: Int              // 今日累计请求数
    let todayCostUSD: Double            // 今日等效 API 费用（美元，按官方单价表估算）
    let activeAgents: [String]          // 近 1 分钟活跃来源（HG 模式下为「本机/虹夏/网关」，本地模式为 Agent 名）
    let topModel: String
    let sources: [HKTokenFlowSource]    // 分源实时流速与今日汇总
    let quotas: [HKQuotaSummary]        // 订阅提供商剩余额度与重置倒计时
    let nodes: [HKNodePulse]            // Mini / WSL / OCI / 网关 4 节点脉搏
    let source: String                  // "hg" | "http" | "cli" | "none"
    let updatedAt: Date?

    static let empty = HKTokenFlowSnapshot(
        available: false,
        windowSeconds: 60,
        effectiveTokensPerSec: 0,
        effectiveTokensPerMin: 0,
        decodeTokensPerSec: 0,
        throughputTokensPerSec: 0,
        activeStreams: 0,
        totalTokensPerSec: 0,
        windowEffectiveTokens: 0,
        windowTotalTokens: 0,
        windowRequests: 0,
        windowCostUSD: 0,
        todayTotalTokens: 0,
        todayRequests: 0,
        todayCostUSD: 0,
        activeAgents: [],
        topModel: "",
        sources: [],
        quotas: [],
        nodes: [],
        source: "none",
        updatedAt: nil
    )

    func toDictionary() -> [String: Any] {
        [
            "available": available,
            "window_sec": windowSeconds,
            "effective_tok_per_sec": round(effectiveTokensPerSec * 10) / 10,
            "effective_tok_per_min": Int64(effectiveTokensPerMin.rounded()),
            "decode_tok_per_sec": round(decodeTokensPerSec * 10) / 10,
            "throughput_tok_per_sec": round(throughputTokensPerSec * 10) / 10,
            "active_streams": activeStreams,
            "total_tok_per_sec": round(totalTokensPerSec * 10) / 10,
            "window_effective_tokens": windowEffectiveTokens,
            "window_total_tokens": windowTotalTokens,
            "window_requests": windowRequests,
            "window_cost_usd": round(windowCostUSD * 10000) / 10000,
            "today_total_tokens": todayTotalTokens,
            "today_requests": todayRequests,
            "today_cost_usd": round(todayCostUSD * 10000) / 10000,
            "active_agents": activeAgents,
            "top_model": topModel,
            "source": source,
            "updated_at": updatedAt.map { Int($0.timeIntervalSince1970 * 1000) } as Any,
        ]
    }
}

/// 即时 Token 流速采集器（优先直连 HG 网关全网流速，无缝降级本机 magpie）：
/// 1. 若本机存在 `~/.config/hachimi/ingest-token`，优先请求 `https://gateway.example.com/api/ingest/live-flow`
///    （约 110ms、<1KB），直接获取 HG 网关直通 + 本机 + 虹夏等全网实时 tok/s 与今日汇总；
/// 2. 若 HG 不可达或未配置令牌，自动降级为本机 magpie HTTP（127.0.0.1:3425），再降级为只读 CLI。
final class HKTokenFlowMonitor {
    static let shared = HKTokenFlowMonitor()
    static let defaultHGEndpoint = "https://gateway.example.com/api/ingest/live-flow"
    static let defaultHGHostDetailBase = "https://gateway.example.com/api/ingest/host-detail"

    private let queue = DispatchQueue(label: "org.hakoniwa.hakoniwa.tokenflow", qos: .utility)
    private let lock = NSLock()
    private var inFlight = false
    private var lastFetchAt: Date = .distantPast
    private var hgUnavailableUntil: Date = .distantPast
    private var httpUnavailableUntil: Date = .distantPast
    private var hostDetailInFlight = false
    private var lastHostDetailFetchAt: Date = .distantPast

    private let session: URLSession = {
        let cfg = URLSessionConfiguration.ephemeral
        cfg.timeoutIntervalForRequest = 2.5
        cfg.timeoutIntervalForResource = 3.5
        cfg.requestCachePolicy = .reloadIgnoringLocalCacheData
        return URLSession(configuration: cfg)
    }()

    func readHGIngestToken() -> String? {
        let home = FileManager.default.homeDirectoryForCurrentUser.path
        let path = "\(home)/.config/hachimi/ingest-token"
        guard let raw = try? String(contentsOfFile: path, encoding: .utf8) else { return nil }
        let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        return trimmed.isEmpty ? nil : trimmed
    }

    func hgEndpointURL() -> URL? {
        URL(string: Self.defaultHGEndpoint)
    }

    func hgHostDetailEndpointURL(node: String = "studio") -> URL? {
        let safe = node.lowercased().filter { $0.isLetter || $0.isNumber || $0 == "-" || $0 == "_" }
        let target = safe.isEmpty ? "studio" : safe
        return URL(string: "\(Self.defaultHGHostDetailBase)?node=\(target)")
    }

    func fetchHostDetail(
        node: String = "studio",
        force: Bool = false,
        minInterval: TimeInterval = 3.0,
        completion: @escaping (HKHostDetailSnapshot?) -> Void
    ) {
        guard let token = readHGIngestToken(), let url = hgHostDetailEndpointURL(node: node) else {
            DispatchQueue.main.async { completion(nil) }
            return
        }
        lock.lock()
        let now = Date()
        if hostDetailInFlight || (!force && now.timeIntervalSince(lastHostDetailFetchAt) < minInterval) {
            lock.unlock()
            return
        }
        hostDetailInFlight = true
        lastHostDetailFetchAt = now
        lock.unlock()

        var req = URLRequest(url: url)
        req.setValue("Bearer \(token)", forHTTPHeaderField: "Authorization")
        req.setValue("application/json", forHTTPHeaderField: "Accept")
        req.setValue("HakoniwaMac/1.0", forHTTPHeaderField: "User-Agent")
        session.dataTask(with: req) { [weak self] data, response, error in
            guard let self else { return }
            var parsed: HKHostDetailSnapshot? = nil
            if error == nil,
               let http = response as? HTTPURLResponse,
               http.statusCode == 200,
               let data {
                parsed = Self.parseHostDetailJSON(data, now: Date())
            }
            self.lock.lock()
            self.hostDetailInFlight = false
            self.lock.unlock()
            DispatchQueue.main.async { completion(parsed) }
        }.resume()
    }

    func findMagpiePath() -> String? {
        let home = FileManager.default.homeDirectoryForCurrentUser.path
        let candidates = [
            "/Applications/magpie.app/Contents/MacOS/magpie",
            "\(home)/.local/bin/magpie-cli",
            "\(home)/.local/bin/magpie",
            "/opt/homebrew/bin/magpie",
        ]
        return candidates.first { FileManager.default.isExecutableFile(atPath: $0) }
    }

    func fetchIfNeeded(force: Bool = false, minInterval: TimeInterval = 3.0, completion: @escaping (HKTokenFlowSnapshot) -> Void) {
        let hgToken = readHGIngestToken()
        lock.lock()
        let now = Date()
        let canUseHG = (hgToken != nil) && (now >= hgUnavailableUntil)
        let useCLIOnly = !canUseHG && (now < httpUnavailableUntil)
        let effectiveInterval: TimeInterval
        if canUseHG {
            effectiveInterval = max(minInterval, 4.0)
        } else if useCLIOnly {
            effectiveInterval = max(minInterval, 12.0)
        } else {
            effectiveInterval = minInterval
        }
        if inFlight || (!force && now.timeIntervalSince(lastFetchAt) < effectiveInterval) {
            lock.unlock()
            return
        }
        inFlight = true
        lastFetchAt = now
        lock.unlock()

        if canUseHG, let token = hgToken {
            fetchViaHGGateway(token: token, completion: completion)
        } else if !useCLIOnly {
            fetchViaLocalHTTP(completion: completion)
        } else {
            fetchViaCLIFallback(completion: completion)
        }
    }

    private func finishFetch(_ snap: HKTokenFlowSnapshot, completion: @escaping (HKTokenFlowSnapshot) -> Void) {
        lock.lock()
        inFlight = false
        lock.unlock()
        DispatchQueue.main.async { completion(snap) }
    }

    private func fetchViaHGGateway(token: String, completion: @escaping (HKTokenFlowSnapshot) -> Void) {
        guard let url = hgEndpointURL() else {
            fetchViaLocalHTTP(completion: completion)
            return
        }
        var req = URLRequest(url: url)
        req.setValue("Bearer \(token)", forHTTPHeaderField: "Authorization")
        req.setValue("application/json", forHTTPHeaderField: "Accept")
        req.setValue("HakoniwaMac/1.0", forHTTPHeaderField: "User-Agent")
        session.dataTask(with: req) { [weak self] data, response, error in
            guard let self else { return }
            if error == nil,
               let http = response as? HTTPURLResponse,
               http.statusCode == 200,
               let data,
               let snap = Self.parseHGFlowJSON(data, now: Date()) {
                self.finishFetch(snap, completion: completion)
                return
            }
            // HG 暂时不可达时 20 秒内走本机兜底
            self.lock.lock()
            self.hgUnavailableUntil = Date().addingTimeInterval(20)
            let canLocalHTTP = Date() >= self.httpUnavailableUntil
            self.lock.unlock()
            if canLocalHTTP {
                self.fetchViaLocalHTTP(completion: completion)
            } else {
                self.fetchViaCLIFallback(completion: completion)
            }
        }.resume()
    }

    private func fetchViaLocalHTTP(completion: @escaping (HKTokenFlowSnapshot) -> Void) {
        guard let url = URL(string: "http://127.0.0.1:3425/v1/magpie/usage/requests?period=today&limit=500") else {
            fetchViaCLIFallback(completion: completion)
            return
        }
        var req = URLRequest(url: url)
        req.setValue("Bearer magpie", forHTTPHeaderField: "Authorization")
        session.dataTask(with: req) { [weak self] data, response, error in
            guard let self else { return }
            if error == nil,
               let http = response as? HTTPURLResponse,
               http.statusCode == 200,
               let data,
               let snap = Self.parseMagpieRequestsJSON(data, now: Date()) {
                self.finishFetch(snap, completion: completion)
                return
            }
            // 本地网关未启动时 30 秒内走 CLI 兜底，避免每 3 秒反复连拒绝端口
            self.lock.lock()
            self.httpUnavailableUntil = Date().addingTimeInterval(30)
            self.lock.unlock()
            self.fetchViaCLIFallback(completion: completion)
        }.resume()
    }

    private func fetchViaCLIFallback(completion: @escaping (HKTokenFlowSnapshot) -> Void) {
        queue.async { [weak self] in
            guard let self else { return }
            guard let bin = self.findMagpiePath() else {
                self.finishFetch(.empty, completion: completion)
                return
            }
            let csv = Self.runMagpieUsageCSV(binaryPath: bin, windowArg: "2m")
            let snap = csv.map { Self.parseMagpieCSV($0, windowSeconds: 120.0, now: Date()) } ?? .empty
            self.finishFetch(snap, completion: completion)
        }
    }

    private static func runMagpieUsageCSV(binaryPath: String, windowArg: String) -> String? {
        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: binaryPath)
        proc.arguments = ["usage", "--csv", "--last", windowArg]
        let outPipe = Pipe()
        proc.standardOutput = outPipe
        proc.standardError = FileHandle.nullDevice
        do {
            try proc.run()
        } catch {
            return nil
        }
        let data = outPipe.fileHandleForReading.readDataToEndOfFile()
        proc.waitUntilExit()
        guard proc.terminationStatus == 0 else { return nil }
        return String(data: data, encoding: .utf8)
    }

    // MARK: - 纯算法解析（供单测直接调用）

    /// 解析 HG 网关 `/api/ingest/live-flow` JSON（全网网关直通 + 多设备聚合）。
    static func parseHGFlowJSON(_ data: Data, now: Date = Date()) -> HKTokenFlowSnapshot? {
        guard let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              (obj["status"] as? String) == "ok" else {
            return nil
        }
        let windowSec = (obj["window_sec"] as? NSNumber)?.doubleValue ?? 60.0
        let effPerSec = max((obj["effective_tok_per_sec"] as? NSNumber)?.doubleValue ?? 0, 0)
        let decPerSec = max((obj["decode_tok_per_sec"] as? NSNumber)?.doubleValue ?? 0, 0)
        let thrPerSec = max((obj["throughput_tok_per_sec"] as? NSNumber)?.doubleValue ?? 0, 0)
        let activeStreams = max((obj["active_streams"] as? NSNumber)?.intValue ?? 0, 0)
        let totPerSec = max((obj["total_tok_per_sec"] as? NSNumber)?.doubleValue ?? 0, 0)
        let winEff = max((obj["window_effective_tokens"] as? NSNumber)?.int64Value ?? 0, 0)
        let winTot = max((obj["window_total_tokens"] as? NSNumber)?.int64Value ?? 0, 0)
        let winReq = max((obj["window_requests"] as? NSNumber)?.intValue ?? 0, 0)
        let winCost = max((obj["window_cost_usd"] as? NSNumber)?.doubleValue ?? 0, 0)
        let todayTot = max((obj["today_total_tokens"] as? NSNumber)?.int64Value ?? 0, 0)
        let todayReq = max((obj["today_calls"] as? NSNumber)?.intValue ?? 0, 0)
        let todayCost = max((obj["today_cost_usd"] as? NSNumber)?.doubleValue ?? 0, 0)
        let activeSources = (obj["active_sources"] as? [String]) ?? []
        let topModel = (obj["top_model"] as? String) ?? ""

        // 合并同名来源（例如 wsl-nijika 与 wsl-niji-hermes 均显示为「虹夏」），避免展开列表重复行
        var mergedOrder: [String] = []
        var mergedMap: [String: HKTokenFlowSource] = [:]
        if let rawSources = obj["sources"] as? [[String: Any]] {
            for item in rawSources {
                let sid = (item["id"] as? String) ?? ""
                let label = (item["label"] as? String) ?? sid
                guard !label.isEmpty else { continue }
                let rate = max((item["effective_tok_per_sec"] as? NSNumber)?.doubleValue ?? 0, 0)
                let tok = max((item["today_tokens"] as? NSNumber)?.int64Value ?? 0, 0)
                let calls = max((item["today_calls"] as? NSNumber)?.intValue ?? 0, 0)
                let srcCost = max((item["today_cost_usd"] as? NSNumber)?.doubleValue ?? 0, 0)
                if let prev = mergedMap[label] {
                    mergedMap[label] = HKTokenFlowSource(
                        id: prev.id,
                        label: label,
                        effectiveTokensPerSec: prev.effectiveTokensPerSec + rate,
                        todayTokens: prev.todayTokens + tok,
                        todayCalls: prev.todayCalls + calls,
                        todayCostUSD: prev.todayCostUSD + srcCost
                    )
                } else {
                    mergedOrder.append(label)
                    mergedMap[label] = HKTokenFlowSource(
                        id: sid.isEmpty ? label : sid,
                        label: label,
                        effectiveTokensPerSec: rate,
                        todayTokens: tok,
                        todayCalls: calls,
                        todayCostUSD: srcCost
                    )
                }
            }
        }
        let parsedSources = mergedOrder.compactMap { mergedMap[$0] }

        var parsedQuotas: [HKQuotaSummary] = []
        if let rawQuotas = obj["quotas"] as? [[String: Any]] {
            for item in rawQuotas {
                guard let qid = item["id"] as? String, !qid.isEmpty else { continue }
                let label = (item["label"] as? String) ?? qid
                let accounts = max((item["accounts"] as? NSNumber)?.intValue ?? 1, 1)
                let primaryPct = min(max((item["primary_pct"] as? NSNumber)?.doubleValue ?? 0, 0), 100)
                let primaryWin = (item["primary_window"] as? String) ?? ""
                let resetAt = (item["reset_at_ms"] as? NSNumber)?.int64Value
                let fh = (item["five_hour_pct"] as? NSNumber)?.doubleValue
                let wk = (item["weekly_pct"] as? NSNumber)?.doubleValue
                parsedQuotas.append(HKQuotaSummary(
                    id: qid,
                    label: label,
                    accounts: accounts,
                    primaryPct: primaryPct,
                    primaryWindow: primaryWin,
                    resetAtMs: resetAt,
                    fiveHourPct: fh,
                    weeklyPct: wk
                ))
            }
        }

        var parsedNodes: [HKNodePulse] = []
        if let rawNodes = obj["nodes"] as? [[String: Any]] {
            for item in rawNodes {
                guard let nid = item["id"] as? String, !nid.isEmpty else { continue }
                let label = (item["label"] as? String) ?? nid
                let status = (item["status"] as? String) ?? "unknown"
                let ageSec = (item["age_sec"] as? NSNumber)?.intValue
                let detail = (item["detail"] as? String) ?? ""
                let servicesSummary = (item["services_summary"] as? String) ?? ""
                var brief: HKNodeBriefMetrics? = nil
                if let m = item["metrics"] as? [String: Any], !m.isEmpty {
                    brief = HKNodeBriefMetrics(
                        cpuPct: (m["cpu_pct"] as? NSNumber)?.doubleValue,
                        cpuTempC: (m["cpu_temp_c"] as? NSNumber)?.doubleValue,
                        load1m: (m["load_1m"] as? NSNumber)?.doubleValue,
                        gpuPct: (m["gpu_pct"] as? NSNumber)?.doubleValue,
                        gpuTempC: (m["gpu_temp_c"] as? NSNumber)?.doubleValue,
                        gpuMemMB: (m["gpu_mem_mb"] as? NSNumber)?.doubleValue,
                        vramUsedGB: (m["vram_used_gb"] as? NSNumber)?.doubleValue,
                        vramTotalGB: (m["vram_total_gb"] as? NSNumber)?.doubleValue,
                        vramPct: (m["vram_pct"] as? NSNumber)?.doubleValue,
                        memPct: (m["mem_pct"] as? NSNumber)?.doubleValue,
                        memUsedGB: (m["mem_used_gb"] as? NSNumber)?.doubleValue,
                        memTotalGB: (m["mem_total_gb"] as? NSNumber)?.doubleValue,
                        swapUsedGB: (m["swap_used_gb"] as? NSNumber)?.doubleValue,
                        memPressure: m["mem_pressure"] as? String,
                        diskPct: (m["disk_pct"] as? NSNumber)?.doubleValue,
                        diskFreeGB: (m["disk_free_gb"] as? NSNumber)?.doubleValue,
                        diskTotalGB: (m["disk_total_gb"] as? NSNumber)?.doubleValue,
                        systemPowerW: (m["system_power_w"] as? NSNumber)?.doubleValue,
                        netDownBps: (m["net_down_bps"] as? NSNumber)?.doubleValue,
                        netUpBps: (m["net_up_bps"] as? NSNumber)?.doubleValue,
                        sampleAgeSec: (m["sample_age_sec"] as? NSNumber)?.intValue
                    )
                }
                parsedNodes.append(HKNodePulse(
                    id: nid,
                    label: label,
                    status: status,
                    ageSec: ageSec,
                    detail: detail,
                    metrics: brief,
                    servicesSummary: servicesSummary
                ))
            }
        }

        return HKTokenFlowSnapshot(
            available: true,
            windowSeconds: windowSec,
            effectiveTokensPerSec: effPerSec,
            effectiveTokensPerMin: effPerSec * 60.0,
            decodeTokensPerSec: decPerSec,
            throughputTokensPerSec: thrPerSec,
            activeStreams: activeStreams,
            totalTokensPerSec: totPerSec,
            windowEffectiveTokens: winEff,
            windowTotalTokens: winTot,
            windowRequests: winReq,
            windowCostUSD: winCost,
            todayTotalTokens: todayTot,
            todayRequests: todayReq,
            todayCostUSD: todayCost,
            activeAgents: activeSources,
            topModel: topModel,
            sources: parsedSources,
            quotas: parsedQuotas,
            nodes: parsedNodes,
            source: "hg",
            updatedAt: now
        )
    }

    /// 解析 HG `/api/ingest/host-detail?node=studio` 详细主机遥测快照。
    static func parseHostDetailJSON(_ data: Data, now: Date = Date()) -> HKHostDetailSnapshot? {
        guard let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              (obj["status"] as? String) == "ok" else {
            return nil
        }
        let available = (obj["available"] as? Bool) ?? false
        let nodeId = (obj["node_id"] as? String) ?? "studio"
        guard available else {
            return HKHostDetailSnapshot(
                available: false, online: false, nodeId: nodeId, ageSec: nil, sampleAgeSec: nil,
                chip: "", hostname: "", localIP: "—", netInterface: "以太网",
                cpuPct: 0, cpuUserPct: 0, cpuSysPct: 0, cpuTempC: nil, load1m: 0, load5m: 0,
                gpuPct: 0, gpuTempC: nil, gpuMemMB: 0,
                memUsedGB: 0, memTotalGB: 0, memAppGB: 0, memWiredGB: 0, memCompressedGB: 0, swapUsedGB: 0, memPressure: "正常",
                diskReadBps: 0, diskWriteBps: 0, diskFreeGB: 0, diskTotalGB: 0, diskPct: 0, volumes: [],
                systemPowerW: nil, fanRPMs: [],
                netDownBps: 0, netUpBps: 0, downHistory: Array(repeating: 0, count: 60), upHistory: Array(repeating: 0, count: 60),
                llm: nil, hakoniwa: nil, kettu: nil, servicesSummary: "",
                topProcessesByCPU: [], topProcessesByMem: [], updatedAt: now
            )
        }
        let m = (obj["metrics"] as? [String: Any]) ?? [:]
        let online = (obj["online"] as? Bool) ?? false
        let ageSec = (obj["age_sec"] as? NSNumber)?.intValue
        let sampleAgeSec = (obj["sample_age_sec"] as? NSNumber)?.intValue

        var volumes: [HKHostVolume] = []
        if let rawVols = m["volumes"] as? [[String: Any]] {
            for v in rawVols {
                guard let name = v["name"] as? String, !name.isEmpty else { continue }
                let mount = (v["mount"] as? String) ?? ""
                let fg = (v["free_gb"] as? NSNumber)?.doubleValue ?? 0
                let tg = (v["total_gb"] as? NSNumber)?.doubleValue ?? 0
                let up = (v["used_pct"] as? NSNumber)?.doubleValue ?? (tg > 0 ? max(0, min(100, (tg - fg) / tg * 100)) : 0)
                volumes.append(HKHostVolume(name: name, mount: mount, freeGB: fg, totalGB: tg, usedPct: up))
            }
        }

        let fanRPMs = (m["fan_rpms"] as? [NSNumber])?.map(\.intValue) ?? []
        let downHistRaw = (obj["down_history"] as? [NSNumber])?.map(\.doubleValue) ?? []
        let upHistRaw = (obj["up_history"] as? [NSNumber])?.map(\.doubleValue) ?? []
        let downHist = downHistRaw.count >= 2 ? downHistRaw : Array(repeating: 0, count: 60)
        let upHist = upHistRaw.count >= 2 ? upHistRaw : Array(repeating: 0, count: 60)

        let svcs = (obj["services"] as? [String: Any]) ?? [:]
        var llm: HKHostLLMStatus? = nil
        if let l = svcs["llm"] as? [String: Any] {
            llm = HKHostLLMStatus(
                name: (l["name"] as? String) ?? "本地模型",
                online: (l["online"] as? Bool) ?? false,
                busySlots: (l["busy_slots"] as? NSNumber)?.intValue ?? 0,
                totalSlots: (l["total_slots"] as? NSNumber)?.intValue ?? 0,
                detail: (l["detail"] as? String) ?? ""
            )
        }
        var hakoniwa: HKHostHakoniwaStatus? = nil
        if let hk = svcs["hakoniwa"] as? [String: Any] {
            hakoniwa = HKHostHakoniwaStatus(
                healthy: (hk["healthy"] as? Bool) ?? false,
                okCount: (hk["ok_count"] as? NSNumber)?.intValue ?? 0,
                totalCount: (hk["total_count"] as? NSNumber)?.intValue ?? 0,
                failed: (hk["failed"] as? [String]) ?? []
            )
        }
        var kettu: HKHostKettuStatus? = nil
        if let kt = svcs["kettu"] as? [String: Any] {
            kettu = HKHostKettuStatus(
                activeSessions: (kt["active_sessions"] as? NSNumber)?.intValue ?? 0,
                workerOnline: (kt["worker_online"] as? Bool) ?? false,
                detail: (kt["detail"] as? String) ?? ""
            )
        }

        func parseProcs(_ raw: Any?) -> [HKProcessSample] {
            guard let arr = raw as? [[String: Any]] else { return [] }
            return arr.compactMap { row in
                guard let name = row["name"] as? String, !name.isEmpty else { return nil }
                let pid = (row["pid"] as? NSNumber)?.int32Value ?? 0
                let cpu = (row["cpu_pct"] as? NSNumber)?.doubleValue ?? 0
                let mem = (row["mem_mb"] as? NSNumber)?.doubleValue ?? 0
                return HKProcessSample(pid: pid, name: name, cpuPercent: max(cpu, 0), memoryMB: max(mem, 0))
            }
        }
        let procs = (obj["processes"] as? [String: Any]) ?? [:]

        return HKHostDetailSnapshot(
            available: true,
            online: online,
            nodeId: nodeId,
            ageSec: ageSec,
            sampleAgeSec: sampleAgeSec,
            chip: (m["chip"] as? String) ?? "",
            hostname: (m["hostname"] as? String) ?? "",
            localIP: (m["local_ip"] as? String) ?? "—",
            netInterface: (m["net_interface"] as? String) ?? "以太网",
            cpuPct: max((m["cpu_pct"] as? NSNumber)?.doubleValue ?? 0, 0),
            cpuUserPct: max((m["cpu_user_pct"] as? NSNumber)?.doubleValue ?? 0, 0),
            cpuSysPct: max((m["cpu_sys_pct"] as? NSNumber)?.doubleValue ?? 0, 0),
            cpuTempC: (m["cpu_temp_c"] as? NSNumber)?.doubleValue,
            load1m: max((m["load_1m"] as? NSNumber)?.doubleValue ?? 0, 0),
            load5m: max((m["load_5m"] as? NSNumber)?.doubleValue ?? 0, 0),
            gpuPct: max((m["gpu_pct"] as? NSNumber)?.doubleValue ?? 0, 0),
            gpuTempC: (m["gpu_temp_c"] as? NSNumber)?.doubleValue,
            gpuMemMB: max((m["gpu_mem_mb"] as? NSNumber)?.doubleValue ?? 0, 0),
            memUsedGB: max((m["mem_used_gb"] as? NSNumber)?.doubleValue ?? 0, 0),
            memTotalGB: max((m["mem_total_gb"] as? NSNumber)?.doubleValue ?? 0, 0),
            memAppGB: max((m["mem_app_gb"] as? NSNumber)?.doubleValue ?? 0, 0),
            memWiredGB: max((m["mem_wired_gb"] as? NSNumber)?.doubleValue ?? 0, 0),
            memCompressedGB: max((m["mem_compressed_gb"] as? NSNumber)?.doubleValue ?? 0, 0),
            swapUsedGB: max((m["swap_used_gb"] as? NSNumber)?.doubleValue ?? 0, 0),
            memPressure: (m["mem_pressure"] as? String) ?? "正常",
            diskReadBps: max((m["disk_read_bps"] as? NSNumber)?.doubleValue ?? 0, 0),
            diskWriteBps: max((m["disk_write_bps"] as? NSNumber)?.doubleValue ?? 0, 0),
            diskFreeGB: max((m["disk_free_gb"] as? NSNumber)?.doubleValue ?? 0, 0),
            diskTotalGB: max((m["disk_total_gb"] as? NSNumber)?.doubleValue ?? 0, 0),
            diskPct: max((m["disk_pct"] as? NSNumber)?.doubleValue ?? 0, 0),
            volumes: volumes,
            systemPowerW: (m["system_power_w"] as? NSNumber)?.doubleValue,
            fanRPMs: fanRPMs,
            netDownBps: max((m["net_down_bps"] as? NSNumber)?.doubleValue ?? 0, 0),
            netUpBps: max((m["net_up_bps"] as? NSNumber)?.doubleValue ?? 0, 0),
            downHistory: downHist,
            upHistory: upHist,
            llm: llm,
            hakoniwa: hakoniwa,
            kettu: kettu,
            servicesSummary: (obj["services_summary"] as? String) ?? "",
            topProcessesByCPU: parseProcs(procs["by_cpu"]),
            topProcessesByMem: parseProcs(procs["by_mem"]),
            updatedAt: now
        )
    }

    private struct IntervalItem {
        let startMs: Double
        let endMs: Double
        let tokens: Double
    }

    private static func unionIntervalMs(_ intervals: [(Double, Double)]) -> Double {
        guard !intervals.isEmpty else { return 0 }
        let sorted = intervals.sorted { $0.0 == $1.0 ? $0.1 < $1.1 : $0.0 < $1.0 }
        var total = 0.0
        var curS = sorted[0].0
        var curE = sorted[0].1
        for iv in sorted.dropFirst() {
            if iv.0 <= curE {
                if iv.1 > curE { curE = iv.1 }
            } else {
                total += (curE - curS)
                curS = iv.0
                curE = iv.1
            }
        }
        total += (curE - curS)
        return total
    }

    private static func activeDecodeRate(_ items: [IntervalItem], winStart: Double, winEnd: Double) -> (active: Double, throughput: Double) {
        let winSec = max((winEnd - winStart) / 1000.0, 1.0)
        var tokSum = 0.0
        var clipped: [(Double, Double)] = []
        for item in items where item.tokens > 0 {
            if item.endMs <= item.startMs {
                if item.endMs >= winStart && item.endMs <= winEnd {
                    tokSum += item.tokens
                }
                continue
            }
            let cs = max(item.startMs, winStart)
            let ce = min(item.endMs, winEnd)
            if ce <= cs { continue }
            tokSum += item.tokens * (ce - cs) / (item.endMs - item.startMs)
            clipped.append((cs, ce))
        }
        guard tokSum > 0 else { return (0, 0) }
        let throughput = tokSum / winSec
        let unionMs = unionIntervalMs(clipped)
        let active = unionMs >= 1000.0 ? min(tokSum * 1000.0 / unionMs, 10_000.0) : throughput
        return (active, throughput)
    }

    /// 解析 magpie 本地 `/v1/magpie/usage/requests` JSON，按完成时间入窗 + 活跃解码区间并集算出即时 tok/s。
    static func parseMagpieRequestsJSON(_ data: Data, now: Date = Date()) -> HKTokenFlowSnapshot? {
        guard let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              let rows = obj["rows"] as? [[String: Any]] else {
            return nil
        }

        let todayIn = max((obj["input"] as? NSNumber)?.int64Value ?? 0, 0)
        let todayOut = max((obj["output"] as? NSNumber)?.int64Value ?? 0, 0)
        let todayCR = max((obj["cache_read"] as? NSNumber)?.int64Value ?? 0, 0)
        let todayCW = max((obj["cache_write"] as? NSNumber)?.int64Value ?? 0, 0)
        let todayTot = todayIn + todayOut + todayCR + todayCW
        let todayCalls = max((obj["calls"] as? NSNumber)?.intValue ?? 0, 0)
        var todayCost = max((obj["cost"] as? NSNumber)?.doubleValue ?? 0, 0)
        if todayCost == 0 {
            for row in rows { todayCost += max((row["cost"] as? NSNumber)?.doubleValue ?? 0, 0) }
        }

        let nowMs = now.timeIntervalSince1970 * 1000.0
        let cutoff60Ms = nowMs - 60_000.0
        let cutoff30Ms = nowMs - 30_000.0

        var tot30: Int64 = 0
        var eff60: Int64 = 0
        var tot60: Int64 = 0
        var cost60: Double = 0
        var req60 = 0
        var globalDecOut60: Double = 0
        var globalDecMs60: Double = 0
        var items: [IntervalItem] = []
        var sessions30: Set<String> = []
        var sessions60: Set<String> = []
        var agentTokens: [String: Int64] = [:]
        var modelTokens: [String: Int64] = [:]

        for row in rows {
            guard let tStr = row["t"] as? String, let ts = parseISO8601(tStr) else { continue }
            let startMs = ts.timeIntervalSince1970 * 1000.0
            let rawDurMs = max((row["ms"] as? NSNumber)?.doubleValue ?? 0, 0)
            let clampedDurMs = min(rawDurMs, 1_800_000.0)
            let endMs = clampedDurMs > 0 ? min(startMs + clampedDurMs, nowMs) : startMs
            if endMs < cutoff60Ms { continue }

            let inp = (row["in"] as? NSNumber)?.int64Value ?? 0
            let out = (row["out"] as? NSNumber)?.int64Value ?? 0
            let reas = (row["reasoning"] as? NSNumber)?.int64Value ?? 0
            let cr = (row["cache_read"] as? NSNumber)?.int64Value ?? 0
            let cw = (row["cache_write"] as? NSNumber)?.int64Value ?? 0
            let cost = (row["cost"] as? NSNumber)?.doubleValue ?? 0
            let ttftMs = max((row["ttft_ms"] as? NSNumber)?.doubleValue ?? 0, 0)

            let eff = max(max(out, 0), max(reas, 0))
            let tot = max(inp, 0) + eff + max(cr, 0) + max(cw, 0)
            if tot == 0 && cost == 0 { continue }

            eff60 += eff
            tot60 += tot
            cost60 += cost
            req60 += 1

            let decMs = (ttftMs > 0 && clampedDurMs > ttftMs) ? (clampedDurMs - ttftMs) : 0
            let validDecode = eff >= 100 && decMs >= 1000.0 && Double(eff) * 1000.0 <= 10_000.0 * decMs
            if validDecode {
                globalDecOut60 += Double(eff)
                globalDecMs60 += decMs
            }

            let model = (row["served_model"] as? String).flatMap { $0.isEmpty ? nil : $0 }
                ?? (row["served"] as? String).flatMap { $0.isEmpty ? nil : $0 }
                ?? (row["model"] as? String) ?? ""
            let sessionId = (row["session"] as? String).flatMap { $0.isEmpty ? nil : $0 } ?? (model.isEmpty ? "default" : model)

            if eff > 0 {
                sessions60.insert(sessionId)
                let ivStart: Double
                // 已知 TTFT 时不再把短工具调用（<1s 解码）回退成整段耗时，避免用 5-15s 首字等待撑大并集分母
                if decMs > 0 {
                    ivStart = endMs - decMs
                } else if ttftMs <= 0 && clampedDurMs >= 1000.0 {
                    ivStart = endMs - clampedDurMs
                } else {
                    ivStart = endMs
                }
                items.append(IntervalItem(startMs: ivStart, endMs: endMs, tokens: Double(eff)))
            }

            if endMs >= cutoff30Ms {
                tot30 += tot
                if eff > 0 { sessions30.insert(sessionId) }
            }

            if let agent = row["agent"] as? String, !agent.isEmpty {
                agentTokens[agent, default: 0] += max(eff, 1)
            }
            if !model.isEmpty {
                modelTokens[model, default: 0] += max(eff, 1)
            }
        }

        let r30 = activeDecodeRate(items, winStart: cutoff30Ms, winEnd: nowMs)
        let r60 = activeDecodeRate(items, winStart: cutoff60Ms, winEnd: nowMs)
        let decPerSec = globalDecMs60 > 0 ? (globalDecOut60 * 1000.0 / globalDecMs60) : 0
        let effPerSec: Double = r30.active > 0 ? r30.active : r60.throughput
        let thrPerSec: Double = r30.active > 0 ? r30.throughput : r60.throughput
        let activeStreams = r30.active > 0 ? sessions30.count : sessions60.count
        let totPerSec: Double = tot30 > 0 ? (Double(tot30) / 30.0) : (Double(tot60) / 60.0)
        let sortedAgents = agentTokens.sorted { $0.value > $1.value }.map(\.key)
        let topModel = modelTokens.max(by: { $0.value < $1.value })?.key ?? ""

        return HKTokenFlowSnapshot(
            available: true,
            windowSeconds: 60,
            effectiveTokensPerSec: effPerSec,
            effectiveTokensPerMin: effPerSec * 60.0,
            decodeTokensPerSec: decPerSec,
            throughputTokensPerSec: thrPerSec,
            activeStreams: activeStreams,
            totalTokensPerSec: totPerSec,
            windowEffectiveTokens: eff60,
            windowTotalTokens: tot60,
            windowRequests: req60,
            windowCostUSD: cost60,
            todayTotalTokens: todayTot,
            todayRequests: todayCalls,
            todayCostUSD: todayCost,
            activeAgents: sortedAgents,
            topModel: topModel,
            sources: [
                HKTokenFlowSource(id: "local", label: "本机", effectiveTokensPerSec: effPerSec, todayTokens: todayTot, todayCalls: todayCalls, todayCostUSD: todayCost),
            ],
            quotas: [],
            nodes: [],
            source: "http",
            updatedAt: now
        )
    }

    static func parseMagpieCSV(_ csv: String, windowSeconds: Double = 120.0, now: Date = Date()) -> HKTokenFlowSnapshot {
        let lines = csv.split(whereSeparator: \.isNewline)
        guard let headerLine = lines.first else {
            return HKTokenFlowSnapshot(
                available: true, windowSeconds: windowSeconds,
                effectiveTokensPerSec: 0, effectiveTokensPerMin: 0,
                decodeTokensPerSec: 0, throughputTokensPerSec: 0, activeStreams: 0,
                totalTokensPerSec: 0,
                windowEffectiveTokens: 0, windowTotalTokens: 0,
                windowRequests: 0, windowCostUSD: 0,
                todayTotalTokens: 0, todayRequests: 0, todayCostUSD: 0,
                activeAgents: [], topModel: "",
                sources: [], quotas: [], nodes: [],
                source: "cli", updatedAt: now
            )
        }
        let headers = parseCSVRow(String(headerLine))
        var col: [String: Int] = [:]
        for (i, h) in headers.enumerated() { col[h.trimmingCharacters(in: .whitespaces)] = i }

        func val(_ row: [String], _ key: String) -> String {
            guard let idx = col[key], idx < row.count else { return "" }
            return row[idx].trimmingCharacters(in: .whitespaces)
        }

        var effTotal: Int64 = 0
        var allTotal: Int64 = 0
        var costTotal: Double = 0
        var reqCount = 0
        var agentTokens: [String: Int64] = [:]
        var modelTokens: [String: Int64] = [:]

        for rawLine in lines.dropFirst() {
            if rawLine.isEmpty { continue }
            let row = parseCSVRow(String(rawLine))
            let inp = Int64(val(row, "input_tokens")) ?? 0
            let out = Int64(val(row, "output_tokens")) ?? 0
            let cw = Int64(val(row, "cache_write_tokens")) ?? 0
            let cr = Int64(val(row, "cache_read_tokens")) ?? 0
            let reas = Int64(val(row, "reasoning_tokens")) ?? 0
            let cost = Double(val(row, "cost_usd")) ?? 0

            let eff = max(max(out, 0), max(reas, 0))
            let tot = max(inp, 0) + eff + max(cw, 0) + max(cr, 0)
            if tot == 0 && cost == 0 { continue }

            effTotal += eff
            allTotal += tot
            costTotal += cost
            reqCount += 1

            let agent = val(row, "agent")
            if !agent.isEmpty { agentTokens[agent, default: 0] += max(eff, 1) }
            let model = val(row, "served_model").isEmpty ? val(row, "model") : val(row, "served_model")
            if !model.isEmpty { modelTokens[model, default: 0] += max(eff, 1) }
        }

        let secs = max(windowSeconds, 1.0)
        let effPerSec = Double(effTotal) / secs
        let totPerSec = Double(allTotal) / secs
        let sortedAgents = agentTokens.sorted { $0.value > $1.value }.map(\.key)
        let topModel = modelTokens.max(by: { $0.value < $1.value })?.key ?? ""

        return HKTokenFlowSnapshot(
            available: true,
            windowSeconds: windowSeconds,
            effectiveTokensPerSec: effPerSec,
            effectiveTokensPerMin: effPerSec * 60.0,
            decodeTokensPerSec: 0,
            throughputTokensPerSec: effPerSec,
            activeStreams: 0,
            totalTokensPerSec: totPerSec,
            windowEffectiveTokens: effTotal,
            windowTotalTokens: allTotal,
            windowRequests: reqCount,
            windowCostUSD: costTotal,
            todayTotalTokens: 0,
            todayRequests: 0,
            todayCostUSD: 0,
            activeAgents: sortedAgents,
            topModel: topModel,
            sources: [],
            quotas: [],
            nodes: [],
            source: "cli",
            updatedAt: now
        )
    }

    static func parseISO8601(_ str: String) -> Date? {
        let f1 = ISO8601DateFormatter()
        f1.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        if let d = f1.date(from: str) { return d }
        let f2 = ISO8601DateFormatter()
        f2.formatOptions = [.withInternetDateTime]
        return f2.date(from: str)
    }

    static func parseCSVRow(_ line: String) -> [String] {
        var fields: [String] = []
        var cur = ""
        var inQuotes = false
        for ch in line {
            if ch == "\"" {
                inQuotes.toggle()
            } else if ch == "," && !inQuotes {
                fields.append(cur)
                cur = ""
            } else {
                cur.append(ch)
            }
        }
        fields.append(cur)
        return fields
    }

    /// 紧凑每秒 Token 流速格式（适合菜单栏与状态行，如 `0t/s`、`248t/s`、`1.4k/s`）
    static func compactRatePerSec(_ tokPerSec: Double) -> String {
        if tokPerSec < 1 { return "0t/s" }
        if tokPerSec < 1000 { return String(format: "%.0ft/s", tokPerSec) }
        if tokPerSec < 100_000 { return String(format: "%.1fk/s", tokPerSec / 1000.0) }
        return String(format: "%.0fk/s", tokPerSec / 1000.0)
    }

    static func compactCount(_ count: Int64) -> String {
        let d = Double(count)
        if d < 1000 { return "\(count)" }
        if d < 1_000_000 { return String(format: "%.1fk", d / 1000.0) }
        if d < 100_000_000 { return String(format: "%.1fM", d / 1_000_000.0) }
        if d < 1_000_000_000 { return String(format: "%.0fM", d / 1_000_000.0) }
        return String(format: "%.2fB", d / 1_000_000_000.0)
    }

    /// 紧凑美元金额（弹窗与灵动岛展示，如 `$0`、`$0.42`、`$18.4`、`$719.5`、`$1.2k`）
    static func compactUSD(_ usd: Double) -> String {
        let v = max(usd, 0)
        if v < 0.005 { return "$0" }
        if v < 10 { return String(format: "$%.2f", v) }
        if v < 1000 { return String(format: "$%.1f", v) }
        if v < 10_000 { return String(format: "$%.2fk", v / 1000.0) }
        return String(format: "$%.1fk", v / 1000.0)
    }

    /// 极窄菜单栏美元格式（控制 5–6 字符不裁切，如 `$0`、`$0.4`、`$18.4`、`$719`、`$1.2k`）
    static func compactBarUSD(_ usd: Double) -> String {
        let v = max(usd, 0)
        if v < 0.05 { return "$0" }
        if v < 100 { return String(format: "$%.1f", v) }
        if v < 1000 { return String(format: "$%.0f", v) }
        return String(format: "$%.1fk", v / 1000.0)
    }

    /// 紧凑重置倒计时格式（如 `45m`、`3h`、`2d`）
    static func compactResetCountdown(_ resetAtMs: Int64?, now: Date = Date()) -> String? {
        guard let resetAtMs else { return nil }
        let remainSec = Int(Double(resetAtMs) / 1000.0 - now.timeIntervalSince1970)
        if remainSec <= 60 { return "即将" }
        if remainSec < 3600 { return "\(remainSec / 60)m" }
        if remainSec < 86400 { return "\(remainSec / 3600)h" }
        return "\(remainSec / 86400)d"
    }
}

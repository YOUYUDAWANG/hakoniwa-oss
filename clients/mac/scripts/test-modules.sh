#!/usr/bin/env bash
# 箱庭 macOS 模块化框架与电脑信息采集器回归自检：
# 1. 校对 shim.js 语法；
# 2. 覆盖按接口网卡差分、新接口加入防尖刺、采集失败跳过、计数重置、睡眠重置、
#    UInt32 CPU 回绕、内存无符号下溢防护、停用态快照与模块启停。
set -euo pipefail

DIR="$(cd "$(dirname "$0")/.." && pwd)"
node --check "$DIR/Resources/shim.js"

TMP_BIN="$(mktemp -t hk-modules-test)"
TMP_MAIN="$(mktemp -t hk-modules-main).swift"
TMP_PRIV_OBJ="$(mktemp -t hk-menubar-priv).o"
TMP_SENS_OBJ="$(mktemp -t hk-sensors).o"
TMP_BRIDGE_H="$(mktemp -t hk-bridge).h"
trap 'rm -f "$TMP_BIN" "$TMP_MAIN" "$TMP_PRIV_OBJ" "$TMP_SENS_OBJ" "$TMP_BRIDGE_H"' EXIT

cat > "$TMP_MAIN" <<'SWIFT'
import AppKit
import Foundation

final class DummyModule: HKNativeModule {
    let id = "test_dummy_module"
    let title = "测试模块"
    let defaultEnabled = true
    private(set) var isRunning = false
    func start() { isRunning = true }
    func stop() { isRunning = false }
}

@main
struct ModulesUnitTestMain {
    static func main() {
        // 1. 紧凑速度格式化
        precondition(HKSystemMetrics.compactSpeed(0) == "0K")
        precondition(HKSystemMetrics.compactSpeed(512) == "0K")
        precondition(HKSystemMetrics.compactSpeed(15_360) == "15.0K")
        precondition(HKSystemMetrics.compactSpeed(256_000) == "250K")
        precondition(HKSystemMetrics.compactSpeed(1_572_864) == "1.5M")
        precondition(HKSystemMetrics.compactSpeed(157_286_400) == "150M")

        // 2. UInt32 CPU 回绕 10 tick 差分验证（不得出现 1.84e19）
        let prevCPU = HKCPUTicks(user: UInt32.max - 4, system: 100, idle: 1000, nice: 0)
        let nextCPU = HKCPUTicks(user: 5, system: 110, idle: 1080, nice: 0) // du=10, ds=10, di=80 => total 20%
        let cpuRes = HKSystemMetrics.computeCPUUsage(prev: prevCPU, current: nextCPU)
        precondition(cpuRes != nil, "CPU 差分不应为空")
        precondition(abs(cpuRes!.total - 20.0) < 0.01, "UInt32 回绕后 CPU 占比应为 20%，实得 \(cpuRes!.total)")

        // 3. 内存减法 purgeable > internal 防下溢
        let memBytes = HKSystemMetrics.computeUsedMemoryBytes(
            internalPages: 100,
            purgeablePages: 250,
            wiredPages: 50,
            compressedPages: 25,
            pageSize: 16384
        )
        precondition(memBytes == 75 * 16384, "purgeable > internal 时应安全钳零而非下溢")

        // 3.5 真机物理网卡读数校验（防止 NET_RT_IFLIST2 路由记录解析被非 IFINFO2 记录提前截断）
        let liveIfaces = HKSystemMetrics.shared.readPhysicalNetworkBytes()
        precondition(liveIfaces != nil && !liveIfaces!.isEmpty, "应能从本机读取到物理 en* 网卡")
        let totalLiveBytes = liveIfaces!.values.reduce(UInt64(0)) { $0 &+ $1.inBytes &+ $1.outBytes }
        precondition(totalLiveBytes > 0, "本机物理网卡累计字节数应大于 0，避免被 RTM_NEWADDR 截断")

        // 3.6 真机 IOKit 磁盘 IO 读数与差分校验
        let liveDisks = HKSystemMetrics.shared.readDiskIOBytes()
        precondition(liveDisks != nil && !liveDisks!.isEmpty, "应能通过 IOKit 读到存储驱动统计")
        let totalDiskBytes = liveDisks!.values.reduce(UInt64(0)) { $0 &+ $1.readBytes &+ $1.writeBytes }
        precondition(totalDiskBytes > 0, "本机磁盘累计读写字节应大于 0")

        // 3.7 Token 实时 HTTP JSON（30s/60s 滑动窗口）与 CSV 兜底解析校验
        let now = Date(timeIntervalSince1970: 1_800_000_000)
        let iso = ISO8601DateFormatter()
        iso.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        let t10sAgo = iso.string(from: now.addingTimeInterval(-10))
        let t50sAgo = iso.string(from: now.addingTimeInterval(-50))
        let t16sAgo = iso.string(from: now.addingTimeInterval(-16))
        let t90sAgo = iso.string(from: now.addingTimeInterval(-90)) // 超过 60s 窗口，应被剔除
        let sampleJSON = """
        {"period":"today","rows":[
          {"t":"\(t10sAgo)","agent":"codex","model":"gpt-6.2-astra","in":2000,"out":1200,"reasoning":400,"cache_read":50000,"cache_write":0,"cost":0.05},
          {"t":"\(t90sAgo)","agent":"claude","model":"claude-opus","in":9999,"out":9999,"reasoning":0,"cache_read":0,"cache_write":0,"cost":1.0}
        ]}
        """.data(using: .utf8)!
        let tfHttp = HKTokenFlowMonitor.parseMagpieRequestsJSON(sampleJSON, now: now)
        precondition(tfHttp != nil && tfHttp!.windowRequests == 1, "60s 窗口应只计 1 条请求")
        precondition(tfHttp!.nodes.isEmpty, "只探测本机的数据不能报告远端机器离线")
        precondition(tfHttp!.windowEffectiveTokens == 1200, "输出 tokens 应只计 output(1200)，不含 input 且不重复加 reasoning")
        precondition(abs(tfHttp!.effectiveTokensPerSec - 40.0) < 0.1, "无耗时兜底时 30s 输出均速应为 40 t/s，实得 \(tfHttp!.effectiveTokensPerSec)")
        precondition(tfHttp!.activeAgents == ["codex"])

        // 3.7b 完成时间入窗 + 解码区间并集（长回复不被漏掉，双对话并发叠加）
        let timedJSON = """
        {"period":"today","rows":[
          {"t":"\(t50sAgo)","agent":"agy","model":"gemini-4-neon","session":"s1","in":5000,"out":4000,"ms":45000,"ttft_ms":5000,"cost":0.04},
          {"t":"\(t16sAgo)","agent":"agy","model":"gemini-4-neon","session":"s2","in":3000,"out":2000,"ms":14000,"ttft_ms":4000,"cost":0.02}
        ]}
        """.data(using: .utf8)!
        let tfTimed = HKTokenFlowMonitor.parseMagpieRequestsJSON(timedJSON, now: now)
        precondition(tfTimed != nil && tfTimed!.windowRequests == 2 && tfTimed!.activeStreams == 2, "长回复应按完成时间入窗并识别 2 路活跃")
        // s1 裁剪后 [-30s,-5s] 贡献 2500 tok；s2 [-12s,-2s] 贡献 2000 tok；并集 [-30s,-2s]=28s => 4500/28 = 160.7 t/s
        precondition(abs(tfTimed!.effectiveTokensPerSec - (4500.0 / 28.0)) < 0.2, "并发并集速率应约 160.7 t/s，实得 \(tfTimed!.effectiveTokensPerSec)")
        precondition(abs(tfTimed!.decodeTokensPerSec - 120.0) < 0.2, "单路均速应为 120 t/s，实得 \(tfTimed!.decodeTokensPerSec)")
        precondition(tfTimed!.effectiveTokensPerSec >= tfTimed!.throughputTokensPerSec, "活跃速率必须不低于净吞吐")

        // 3.7c 短工具调用（解码 <1s、TTFT 8s）不能把 TTFT 塞进活跃分母，11.5 分钟长思考也不能被 600s 截断
        let t15sAgo = iso.string(from: now.addingTimeInterval(-15))
        let t26sAgo = iso.string(from: now.addingTimeInterval(-26.4))
        let burstJSON = """
        {"period":"today","rows":[
          {"t":"\(t15sAgo)","agent":"agy","model":"gemini-4-neon","session":"b1","in":1000,"out":1000,"ms":10000,"ttft_ms":5000,"cost":0.01},
          {"t":"\(t26sAgo)","agent":"agy","model":"gemini-4-neon","session":"b2","in":1000,"out":80,"ms":8400,"ttft_ms":8000,"cost":0.01}
        ]}
        """.data(using: .utf8)!
        let tfBurst = HKTokenFlowMonitor.parseMagpieRequestsJSON(burstJSON, now: now)
        precondition(tfBurst != nil && abs(tfBurst!.effectiveTokensPerSec - 200.0) < 0.5, "短调用不应带入 TTFT 撑大分母，应约 200 t/s，实得 \(tfBurst?.effectiveTokensPerSec ?? -1)")

        precondition(HKTokenFlowMonitor.compactRatePerSec(248) == "248t/s")
        precondition(HKTokenFlowMonitor.compactRatePerSec(1450) == "1.4k/s" || HKTokenFlowMonitor.compactRatePerSec(1450) == "1.5k/s")
        precondition(HKTokenFlowMonitor.compactCount(145_000_000) == "145M")
        precondition(HKTokenFlowMonitor.compactCount(1_120_000_000) == "1.12B")

        let resetSoonMs = Int64((now.timeIntervalSince1970 + 7200) * 1000)
        let hgJSON = """
        {"status":"ok","source":"hg","window_sec":60,"effective_tok_per_sec":312.5,"decode_tok_per_sec":162.0,"throughput_tok_per_sec":140.0,"active_streams":2,"total_tok_per_sec":42000.0,"window_effective_tokens":9375,"window_total_tokens":1260000,"window_requests":12,"window_cost_usd":0.18,"today_total_tokens":145000000,"today_calls":940,"active_sources":["本机","虹夏","网关"],"top_model":"gpt-6.2-astra","sources":[{"id":"mbp","label":"本机","effective_tok_per_sec":210.0,"today_tokens":100000000,"today_calls":500},{"id":"wsl-nijika","label":"虹夏","effective_tok_per_sec":20.0,"today_tokens":30000000,"today_calls":200},{"id":"wsl-niji-hermes","label":"虹夏","effective_tok_per_sec":5.0,"today_tokens":5000000,"today_calls":40}],"quotas":[{"id":"codex","label":"Codex","accounts":2,"primary_pct":39.0,"primary_window":"周","reset_at_ms":\(resetSoonMs),"five_hour_pct":93.0,"weekly_pct":69.5}],"nodes":[{"id":"mini","label":"Mini","status":"online","age_sec":0,"detail":"在线"},{"id":"wsl","label":"WSL","status":"online","age_sec":12,"detail":"12秒前同步"},{"id":"unreported","label":"未报告"},{"id":"gateway","label":"网关","status":"offline"}]}
        """.data(using: .utf8)!
        let tfHG = HKTokenFlowMonitor.parseHGFlowJSON(hgJSON, now: now)
        precondition(tfHG != nil && tfHG!.source == "hg" && tfHG!.todayTotalTokens == 145_000_000, "HG live-flow 解析失败")
        precondition(abs(tfHG!.effectiveTokensPerSec - 312.5) < 0.01 && abs(tfHG!.decodeTokensPerSec - 162.0) < 0.01 && tfHG!.activeStreams == 2 && tfHG!.activeAgents == ["本机", "虹夏", "网关"])
        precondition(tfHG!.sources.count == 2, "同名来源「虹夏」应合并为 1 行，实得 \(tfHG!.sources.count)")
        precondition(tfHG!.sources[1].todayTokens == 35_000_000 && abs(tfHG!.sources[1].effectiveTokensPerSec - 25.0) < 0.01, "合并后的虹夏用量与速率不匹配")
        precondition(tfHG!.quotas.count == 1 && tfHG!.quotas[0].label == "Codex" && abs(tfHG!.quotas[0].primaryPct - 39.0) < 0.01, "额度摘要解析失败")
        precondition(HKTokenFlowMonitor.compactResetCountdown(resetSoonMs, now: now) == "2h", "重置倒计时格式不匹配")
        precondition(tfHG!.nodes.map(\.status) == ["online", "online", "unknown", "offline"], "网关未报告的节点不能被判为离线")

        precondition(UserDefaults.standard.string(forKey: "hk.tokenFlow.hgEndpoint") == "http://example.invalid/collect")
        let gateway = HKTokenFlowMonitor.shared.hgEndpointURL()
        precondition(gateway?.absoluteString == "https://gateway.example.com/api/ingest/live-flow", "本机偏好不能更改采集密钥的去向")

        // 需要登录的 macOS 桌面会话：这是收纳模块自己的窗口，未构建或启动本机监控。
        if CommandLine.arguments.contains("--manager-ui") {
            _ = NSApplication.shared
            let anchorWindow = NSWindow(contentRect: NSRect(x: 200, y: 400, width: 100, height: 40),
                                        styleMask: [.titled], backing: .buffered, defer: false)
            anchorWindow.orderFront(nil)
            let vault = MenuBarVaultModule.shared
            vault.showManager(relativeTo: anchorWindow.contentView!)
            precondition(vault.managerPopover?.isShown == true, "关闭本机监控时也能打开收纳管理")
            vault.managerPopover?.close()
            anchorWindow.orderOut(nil)
        }

        let sampleCSV = """
        time,agent,model,served_model,input_tokens,output_tokens,cache_write_tokens,cache_read_tokens,reasoning_tokens,cost_usd
        2026-11-28T15:47:59Z,codex,gpt-6.2-astra,,1000,500,0,10000,300,0.05
        2026-11-28T15:47:50Z,agy,gemini-4-neon,gemini-4-neon,2000,1000,0,20000,0,0.08
        """
        let tf = HKTokenFlowMonitor.parseMagpieCSV(sampleCSV, windowSeconds: 120.0)
        precondition(tf.available && tf.windowRequests == 2, "应解析出 2 条请求")
        precondition(tf.windowEffectiveTokens == 1500, "CSV 输出 tokens 应只计输出 1500，实得 \(tf.windowEffectiveTokens)")
        precondition(tf.activeAgents.first == "agy", "最高输出 Agent 应为 agy")

        // 4. 网卡差分夹具：基线、正常增量、新接口加入防历史尖刺、失败跳过、计数重置、睡眠重置
        let metrics = HKSystemMetrics.shared
        metrics.start()
        // 4.0 原生防休眠开关与 stop() 自动释放校验
        precondition(metrics.setKeepAwake(true) && metrics.keepAwakeEnabled, "开启原生 IOKit 防休眠应成功")
        metrics.toggleKeepAwake()
        precondition(!metrics.keepAwakeEnabled, "切换关闭防休眠应释放断言")
        precondition(metrics.setKeepAwake(true) && metrics.keepAwakeEnabled)
        metrics.stop()
        precondition(!metrics.keepAwakeEnabled, "停止模块时应自动释放防休眠断言")
        metrics.start()
        metrics.resetBaselines()
        metrics.sessionDownBytes = 0
        metrics.sessionUpBytes = 0
        metrics.peakDownBps = 0
        metrics.peakUpBps = 0

        metrics.ingestNetworkSample(
            interfaces: ["en0": HKInterfaceBytes(inBytes: 1_000_000, outBytes: 500_000)],
            timestamp: 100.0
        )
        metrics.ingestNetworkSample(
            interfaces: ["en0": HKInterfaceBytes(inBytes: 1_200_000, outBytes: 550_000)],
            timestamp: 102.0
        )
        precondition(abs(metrics.downloadBps - 100_000) < 1.0, "正常增量下行应为 100KB/s")
        precondition(abs(metrics.uploadBps - 25_000) < 1.0, "正常增量上行应为 25KB/s")
        precondition(metrics.sessionDownBytes == 200_000, "累计下行应为 200KB")

        // 新加入已有历史流量 9GB 的 en4，不得算作本轮突发流量
        metrics.ingestNetworkSample(
            interfaces: [
                "en0": HKInterfaceBytes(inBytes: 1_210_000, outBytes: 552_000),
                "en4": HKInterfaceBytes(inBytes: 9_000_000_000, outBytes: 3_000_000_000),
            ],
            timestamp: 104.0
        )
        precondition(abs(metrics.downloadBps - 5_000) < 1.0, "新接口历史流量不应污染速率，实得 \(metrics.downloadBps)")
        precondition(metrics.peakDownBps < 200_000, "峰值不应出现历史流量尖刺")

        // 采集失败轮次 (nil) 应跳过，后续恢复仍只计真实增量
        metrics.ingestNetworkSample(interfaces: nil, timestamp: 106.0)
        metrics.ingestNetworkSample(
            interfaces: [
                "en0": HKInterfaceBytes(inBytes: 1_214_000, outBytes: 556_000),
                "en4": HKInterfaceBytes(inBytes: 9_000_004_000, outBytes: 3_000_000_000),
            ],
            timestamp: 108.0
        )
        precondition(abs(metrics.downloadBps - 2_000) < 1.0, "跳过失败轮次后应平滑计算 (8000B / 4s = 2000B/s)")

        // 接口计数回落重置不应溢出
        metrics.ingestNetworkSample(
            interfaces: ["en0": HKInterfaceBytes(inBytes: 100, outBytes: 50)],
            timestamp: 110.0
        )
        precondition(metrics.downloadBps == 0 && metrics.uploadBps == 0, "计数重置时本轮增量应为 0")

        // 4.5 磁盘 IO 差分夹具（含新挂载卷历史流量防尖刺与失败跳过）
        metrics.resetBaselines()
        metrics.ingestDiskSample(devices: [1: HKDiskBytes(readBytes: 500_000, writeBytes: 1_000_000)], timestamp: 200.0)
        metrics.ingestDiskSample(
            devices: [
                1: HKDiskBytes(readBytes: 700_000, writeBytes: 1_400_000),
                2: HKDiskBytes(readBytes: 9_000_000_000, writeBytes: 9_000_000_000),
            ],
            timestamp: 202.0
        )
        precondition(abs(metrics.diskReadBps - 100_000) < 1.0, "磁盘读速应为 100KB/s")
        precondition(abs(metrics.diskWriteBps - 200_000) < 1.0, "磁盘写速应为 200KB/s")

        // 5. 运行态与停用态快照校验
        metrics.refreshFullSnapshot(publish: false)
        let activeSnap = metrics.snapshotDictionary()
        precondition((activeSnap["enabled"] as? Bool) == true, "运行态快照应标记 enabled=true")
        precondition((activeSnap["mem_total_gb"] as? Double ?? 0) > 1.0, "内存总量应大于 1GB")
        precondition(JSONSerialization.isValidJSONObject(activeSnap), "运行态快照必须是合法 JSON")

        metrics.stop()
        let disabledSnap = metrics.snapshotDictionary()
        precondition((disabledSnap["enabled"] as? Bool) == false, "停用态快照应标记 enabled=false")
        precondition(metrics.downloadBps == 0 && metrics.uploadBps == 0, "停用后瞬时速率应清零")

        // 6. 模块管理器启停测试
        let mgr = HKModuleManager.shared
        let dummy = DummyModule()
        defer { UserDefaults.standard.removeObject(forKey: "hk.module.enabled.\(dummy.id)") }
        mgr.register(dummy)
        precondition(dummy.isRunning && mgr.isEnabled(dummy.id))
        mgr.setEnabled(dummy.id, false)
        precondition(!dummy.isRunning && !mgr.isEnabled(dummy.id))
        mgr.setEnabled(dummy.id, true)
        precondition(dummy.isRunning && mgr.isEnabled(dummy.id))
        mgr.setEnabled(dummy.id, false)

        // 7. 菜单栏收纳过滤与白名单计算校验
        precondition(MenuBarVaultModule.shouldIncludeApp(
            bundleID: "net.activitywatch.ActivityWatch",
            bundlePath: "/Applications/ActivityWatch.app",
            activationPolicy: .prohibited,
            ownBundleID: "org.hakoniwa.hakoniwa"
        ), "应纳入 /Applications 下的 ActivityWatch 等顶层后台菜单栏 App")
        precondition(!MenuBarVaultModule.shouldIncludeApp(
            bundleID: "com.tencent.flue.WeChatAppEx",
            bundlePath: "/Applications/WeChat.app/Contents/MacOS/WeChatAppEx.app",
            activationPolicy: .accessory,
            ownBundleID: "org.hakoniwa.hakoniwa"
        ), "应剔除 WeChatAppEx 重复 Helper")
        precondition(!MenuBarVaultModule.shouldIncludeApp(
            bundleID: "com.google.Chrome.helper",
            bundlePath: "/Applications/Google Chrome.app/Contents/Frameworks/Helper.app",
            activationPolicy: .accessory,
            ownBundleID: "org.hakoniwa.hakoniwa"
        ), "应剔除 Helper 进程")
        let allow = MenuBarVaultModule.computeAllowlist(
            running: ["org.hakoniwa.hakoniwa", "io.tailscale.ipn.macsys", "net.activitywatch.ActivityWatch"],
            known: [],
            hidden: ["io.tailscale.ipn.macsys", "org.hakoniwa.hakoniwa"],
            ownBundleID: "org.hakoniwa.hakoniwa"
        )
        precondition(allow.contains("org.hakoniwa.hakoniwa") && !allow.contains("io.tailscale.ipn.macsys"), "白名单必须永不隐藏自身并精确排除目标")

        let parsedAgent = MenuBarVaultModule.parseMenuBarAgentBundleIDs(from: [
            "TrailingItemPreferredPositions": [
                "module:Clock": 0,
                "status:com.tencent.xinWeChat::Item-0": 411,
                "status:io.tailscale.ipn.macsys::Item-0": 355,
                "status:GamePolicyAgent::Item-0": 129.5,
            ]
        ])
        precondition(parsedAgent == ["com.tencent.xinWeChat", "io.tailscale.ipn.macsys"], "应精确提取 MenuBarAgent 第三方状态项 BundleID")
        precondition(MenuBarVaultModule.isLikelyMenuBarApp(bundleID: "com.tencent.xinWeChat", activationPolicy: .regular, agentBundleIDs: parsedAgent))
        precondition(MenuBarVaultModule.isLikelyMenuBarApp(bundleID: "dev.kdrag0n.MacVirt", activationPolicy: .accessory, agentBundleIDs: parsedAgent))
        precondition(!MenuBarVaultModule.isLikelyMenuBarApp(bundleID: "dev.warp.Warp-Stable", activationPolicy: .regular, agentBundleIDs: parsedAgent))

        // 8. 硬件传感器（AppleSMC 温度/风扇/功耗 + IOAccelerator GPU + 进程排行解析）校验
        let smc = HKHardwareSensors.readSMCSnapshot()
        precondition((smc["cpu_temp_c"] as? NSNumber)?.doubleValue ?? 0 > 15.0, "本机应能通过 AppleSMC 读到有效 CPU 温度")
        precondition((smc["system_power_w"] as? NSNumber)?.doubleValue ?? 0 > 0.5, "本机应能通过 AppleSMC 读到整机功耗")
        let gpu = HKSystemMetrics.shared.readGPUStats()
        precondition(gpu != nil, "本机应能通过 IOAccelerator 读到 GPU 指标")
        let samplePS = """
          PID  %CPU    RSS COMM
          101  88.5 524288 /Applications/T3 Code.app/Contents/MacOS/T3 Code
          202  12.0 2097152 /Applications/OrbStack.app/Contents/MacOS/OrbStack Helper
          303   0.1   4096 /bin/ps
        """
        let byCPU = HKSystemMetrics.parseProcessLines(samplePS, sortBy: .cpu, limit: 5)
        precondition(byCPU.count == 2 && byCPU[0].pid == 101 && byCPU[0].name == "T3 Code", "按 CPU 排序应剔除 ps 且置顶高 CPU 进程")
        let byMem = HKSystemMetrics.parseProcessLines(samplePS, sortBy: .memory, limit: 5)
        precondition(byMem.count == 2 && byMem[0].pid == 202 && abs(byMem[0].memoryMB - 2048.0) < 0.1, "按内存排序应置顶高内存进程")

        // 9. 全节点资源摘要与 Mac Studio 详细遥测解析校验
        let hostDetailURL = HKTokenFlowMonitor.shared.hgHostDetailEndpointURL(node: "studio/../../evil")
        precondition(hostDetailURL?.absoluteString == "https://gateway.example.com/api/ingest/host-detail?node=studioevil", "host-detail 端点必须锁定官方 HG 域名并过滤非法路径字符")

        let richNodesJSON = """
        {"status":"ok","source":"hg","window_sec":60,"effective_tok_per_sec":10,"nodes":[
          {"id":"oci","label":"OCI","status":"online","age_sec":42,"detail":"42秒前心跳","services_summary":"服务 4/4","metrics":{"cpu_pct":4.5,"mem_used_gb":8.3,"mem_total_gb":22.4,"disk_pct":76.0,"disk_free_gb":43.8,"load_1m":2.1}},
          {"id":"wsl","label":"WSL","status":"online","age_sec":10,"detail":"10秒前心跳","metrics":{"cpu_pct":3.0,"gpu_pct":12.0,"gpu_temp_c":35.0,"vram_used_gb":1.5,"vram_total_gb":16.0}}
        ]}
        """.data(using: .utf8)!
        let richFlow = HKTokenFlowMonitor.parseHGFlowJSON(richNodesJSON, now: now)
        precondition(richFlow != nil && richFlow!.nodes.count == 2)
        precondition(richFlow!.nodes[0].servicesSummary == "服务 4/4" && abs((richFlow!.nodes[0].metrics?.cpuPct ?? -1) - 4.5) < 0.01, "OCI 节点资源摘要与服务汇总解析失败")
        precondition(abs((richFlow!.nodes[1].metrics?.vramUsedGB ?? -1) - 1.5) < 0.01, "WSL 节点 GPU/显存摘要解析失败")

        let studioDetailJSON = """
        {"status":"ok","available":true,"online":true,"node_id":"studio","age_sec":2,"sample_age_sec":3,"services_summary":"模型 1/2 · 箱庭 8/8",
         "metrics":{"chip":"Apple M4 Max","local_ip":"192.168.10.162","net_interface":"以太网","cpu_pct":42.5,"cpu_temp_c":64.0,"load_1m":8.4,"load_5m":7.2,"gpu_pct":28.0,"gpu_temp_c":50.0,"gpu_mem_mb":16384,"mem_used_gb":44.2,"mem_total_gb":64.0,"swap_used_gb":1.2,"mem_pressure":"正常","disk_read_bps":1048576,"disk_write_bps":2097152,"disk_free_gb":82.0,"disk_total_gb":460.4,"disk_pct":82.2,"system_power_w":45.5,"fan_rpms":[1325,1327],"net_down_bps":5242880,"net_up_bps":1048576,"volumes":[{"name":"内置盘","mount":"/System/Volumes/Data","free_gb":82.0,"total_gb":460.4,"used_pct":82.2},{"name":"写真","mount":"/Volumes/写真","free_gb":267.0,"total_gb":477.0,"used_pct":44.0}]},
         "down_history":[0,1048576,5242880],"up_history":[0,262144,1048576],
         "services":{"llm":{"name":"Qwen4-35B","online":true,"busy_slots":1,"total_slots":2,"detail":"1/2 推理中"},"hakoniwa":{"healthy":true,"ok_count":8,"total_count":8,"failed":[]},"kettu":{"active_sessions":3,"worker_online":true,"detail":"3 路 Agent"}},
         "processes":{"by_cpu":[{"pid":10,"name":"llama-server","cpu_pct":65.0,"mem_mb":24000}],"by_mem":[{"pid":10,"name":"llama-server","cpu_pct":65.0,"mem_mb":24000}]}}
        """.data(using: .utf8)!
        let sd = HKTokenFlowMonitor.parseHostDetailJSON(studioDetailJSON, now: now)
        precondition(sd != nil && sd!.available && sd!.online, "Studio 详情解析失败")
        precondition(sd!.volumes.count == 2 && sd!.volumes[1].name == "写真", "Studio 多卷解析失败")
        precondition(sd!.llm?.busySlots == 1 && sd!.hakoniwa?.okCount == 8 && sd!.kettu?.activeSessions == 3, "Studio 业务脉搏解析失败")
        precondition(sd!.topProcessesByCPU.first?.name == "llama-server" && sd!.fanRPMs == [1325, 1327], "Studio 进程与风扇解析失败")

        print("PASS: macOS modular system monitor & manager regression tests")
    }
}
SWIFT

cat > "$TMP_BRIDGE_H" <<EOF
#import "$DIR/Sources/Modules/HKMenuBarPrivate.h"
#import "$DIR/Sources/Modules/HKHardwareSensors.h"
EOF

clang -fobjc-arc -c "$DIR/Sources/Modules/HKMenuBarPrivate.m" -o "$TMP_PRIV_OBJ"
clang -fobjc-arc -c "$DIR/Sources/Modules/HKHardwareSensors.m" -o "$TMP_SENS_OBJ"
swiftc -parse-as-library -target arm64-apple-macos14.0 \
    -import-objc-header "$TMP_BRIDGE_H" \
    -framework IOKit -framework SystemConfiguration -framework AppKit \
    "$TMP_PRIV_OBJ" \
    "$TMP_SENS_OBJ" \
    "$DIR/Sources/Modules/HKModule.swift" \
    "$DIR/Sources/Modules/HKTokenFlowMonitor.swift" \
    "$DIR/Sources/Modules/HKSystemMetrics.swift" \
    "$DIR/Sources/Modules/MenuBarVaultModule.swift" \
    "$TMP_MAIN" \
    -o "$TMP_BIN"

"$TMP_BIN" -hk.tokenFlow.hgEndpoint http://example.invalid/collect "$@"

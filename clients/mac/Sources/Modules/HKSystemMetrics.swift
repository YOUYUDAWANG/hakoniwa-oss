import AppKit
import Foundation
import Darwin
import IOKit.ps
import IOKit.pwr_mgt
import SystemConfiguration

enum HKBarDisplayMode: String, CaseIterable {
    case networkOnly = "network"
    case networkAndCPU = "network_cpu"
    case networkAndToken = "network_token"
    case networkAndCost = "network_cost"

    var label: String {
        switch self {
        case .networkOnly: return "网速"
        case .networkAndCPU: return "CPU"
        case .networkAndToken: return "Token"
        case .networkAndCost: return "费用"
        }
    }

    var menuLabel: String {
        switch self {
        case .networkOnly: return "仅网速"
        case .networkAndCPU: return "网速 + CPU"
        case .networkAndToken: return "网速 + Token"
        case .networkAndCost: return "网速 + 今日费用"
        }
    }

    var needsTokenFlow: Bool {
        self == .networkAndToken || self == .networkAndCost
    }
}

struct HKSpeedParts {
    let value: String
    let unit: String
}

struct HKInterfaceBytes: Equatable {
    let inBytes: UInt64
    let outBytes: UInt64
}

struct HKDiskBytes: Equatable {
    let readBytes: UInt64
    let writeBytes: UInt64
}

struct HKCPUTicks: Equatable {
    let user: UInt32
    let system: UInt32
    let idle: UInt32
    let nice: UInt32
}

enum HKProcessSortMode: String, CaseIterable {
    case cpu = "cpu"
    case memory = "memory"

    var label: String {
        switch self {
        case .cpu: return "按 CPU"
        case .memory: return "按内存"
        }
    }
}

struct HKProcessSample: Identifiable, Equatable {
    let pid: Int32
    let name: String
    let cpuPercent: Double
    let memoryMB: Double

    var id: Int32 { pid }
}

/// 轻量级 Darwin 原生系统指标采集器（零子进程）：
/// - 使用 loadUnaligned 读取 64 位 NET_RT_IFLIST2 物理 en* 网卡流量，按接口维护基线，
///   自动跳过采集失败轮次与睡眠唤醒尖刺，避免 4GB 溢出与 VPN/utun 重复统计；
/// - 面板收起且为「仅网速」模式时仅读网卡计数，网页需要时按需全量新鲜采样。
final class HKSystemMetrics: ObservableObject {
    static let shared = HKSystemMetrics()

    @Published var downloadBps: Double = 0
    @Published var uploadBps: Double = 0
    @Published var peakDownBps: Double = 0
    @Published var peakUpBps: Double = 0
    @Published var sessionDownBytes: UInt64 = 0
    @Published var sessionUpBytes: UInt64 = 0
    @Published var downHistory: [Double] = Array(repeating: 0, count: 60)
    @Published var upHistory: [Double] = Array(repeating: 0, count: 60)

    @Published var cpuUsage: Double = 0
    @Published var cpuUser: Double = 0
    @Published var cpuSystem: Double = 0
    @Published var loadAvg1m: Double = 0
    @Published var loadAvg5m: Double = 0

    @Published var gpuUsage: Double = 0
    @Published var gpuMemMB: Double = 0

    @Published var cpuTempC: Double?
    @Published var gpuTempC: Double?
    @Published var fanRPMs: [Int] = []
    @Published var systemPowerW: Double?

    @Published var memUsedGB: Double = 0
    @Published var memAppGB: Double = 0
    @Published var memWiredGB: Double = 0
    @Published var memCompressedGB: Double = 0
    @Published var swapUsedGB: Double = 0
    @Published var memTotalGB: Double = Double(ProcessInfo.processInfo.physicalMemory) / 1_073_741_824.0
    @Published var memPressureText: String = "正常"

    @Published var diskFreeGB: Double = 0
    @Published var diskTotalGB: Double = 0
    @Published var diskReadBps: Double = 0
    @Published var diskWriteBps: Double = 0
    @Published var peakDiskWriteBps: Double = 0

    @Published var tokenFlow: HKTokenFlowSnapshot = .empty
    @Published var studioDetail: HKHostDetailSnapshot = .empty

    var isStudioDetailNeeded: Bool = false {
        didSet {
            if isStudioDetailNeeded && isPopoverOpen && isRunning {
                refreshStudioDetail(force: true)
            }
        }
    }

    /// 一键防休眠状态（原生 IOKit IOPMAssertion，App 退出自动释放）
    @Published private(set) var keepAwakeEnabled: Bool = false
    @Published private(set) var keepAwakeSince: Date? = nil
    private var keepAwakeAssertionID: IOPMAssertionID = 0

    @Published var hasBattery: Bool = false
    @Published var batteryPercent: Int = 0
    @Published var batteryCharging: Bool = false
    @Published var batteryExternalConnected: Bool = false
    @Published var batteryHealthPct: Int?
    @Published var batteryCycleCount: Int?
    @Published var batteryTempC: Double?
    @Published var batteryPowerW: Double?
    @Published var adapterWatts: Int?
    @Published var batteryTimeRemainingMin: Int?

    @Published var topProcesses: [HKProcessSample] = []
    @Published var processSortMode: HKProcessSortMode = .cpu {
        didSet {
            if isPopoverOpen && isProcessTabActive && isRunning {
                refreshTopProcesses(force: true)
            }
        }
    }
    var isProcessTabActive: Bool = false {
        didSet {
            if isProcessTabActive && isPopoverOpen && isRunning {
                refreshTopProcesses(force: true)
            }
        }
    }

    @Published var primaryInterface: String = "Wi-Fi"
    @Published var localIP: String = "—"

    @Published var displayMode: HKBarDisplayMode {
        didSet {
            UserDefaults.standard.set(displayMode.rawValue, forKey: "hk.sysmon.displayMode")
            if displayMode.needsTokenFlow && isRunning {
                refreshTokenFlow(force: true)
            }
            onStatusBarNeedsUpdate?()
        }
    }

    @Published var refreshInterval: Double {
        didSet {
            UserDefaults.standard.set(refreshInterval, forKey: "hk.sysmon.refreshInterval")
            if isRunning { restartTimer() }
        }
    }

    var isPopoverOpen: Bool = false {
        didSet {
            if isPopoverOpen && isRunning {
                refreshFullSnapshot(publish: false)
                refreshTokenFlow(force: true)
                if isStudioDetailNeeded {
                    refreshStudioDetail(force: true)
                }
            }
        }
    }

    var onStatusBarNeedsUpdate: (() -> Void)?

    private(set) var isRunning = false
    private var timer: Timer?
    private var wakeObserver: NSObjectProtocol?

    private var prevPerInterface: [String: HKInterfaceBytes] = [:]
    private var prevTimestamp: TimeInterval?
    private var prevPerDisk: [UInt64: HKDiskBytes] = [:]
    private var prevDiskTimestamp: TimeInterval?
    private var prevCPUTicks: HKCPUTicks?
    private var tickCount = 0
    private let processQueue = DispatchQueue(label: "org.hakoniwa.hakoniwa.procscan", qos: .utility)
    private var processFetchInFlight = false
    private var lastProcessFetchAt: Date = .distantPast

    private init() {
        let savedMode = UserDefaults.standard.string(forKey: "hk.sysmon.displayMode") ?? HKBarDisplayMode.networkOnly.rawValue
        self.displayMode = HKBarDisplayMode(rawValue: savedMode) ?? .networkOnly
        let savedInterval = UserDefaults.standard.double(forKey: "hk.sysmon.refreshInterval")
        self.refreshInterval = (savedInterval >= 1.0 && savedInterval <= 5.0) ? savedInterval : 2.0
    }

    func start() {
        guard !isRunning else { return }
        isRunning = true
        resetBaselines()
        observeSystemWake()
        sampleNetworkBytes()
        sampleDiskIO()
        refreshFullSnapshot(publish: true)
        restartTimer()
    }

    func stop() {
        guard isRunning else { return }
        isRunning = false
        timer?.invalidate()
        timer = nil
        if let obs = wakeObserver {
            NSWorkspace.shared.notificationCenter.removeObserver(obs)
            wakeObserver = nil
        }
        downloadBps = 0
        uploadBps = 0
        diskReadBps = 0
        diskWriteBps = 0
        setKeepAwake(false)
        resetBaselines()
        HKModuleManager.shared.onSystemInfoSnapshot?(disabledSnapshotDictionary())
    }

    deinit {
        if keepAwakeAssertionID != 0 {
            IOPMAssertionRelease(keepAwakeAssertionID)
            keepAwakeAssertionID = 0
        }
    }

    func toggleKeepAwake() {
        setKeepAwake(!keepAwakeEnabled)
    }

    @discardableResult
    func setKeepAwake(_ enabled: Bool) -> Bool {
        if enabled {
            if keepAwakeAssertionID != 0 {
                keepAwakeEnabled = true
                return true
            }
            var assertionID: IOPMAssertionID = 0
            let reason = "箱庭一键防休眠" as CFString
            let type = kIOPMAssertionTypePreventUserIdleDisplaySleep as CFString
            let status = IOPMAssertionCreateWithName(type, IOPMAssertionLevel(kIOPMAssertionLevelOn), reason, &assertionID)
            if status == kIOReturnSuccess {
                keepAwakeAssertionID = assertionID
                keepAwakeEnabled = true
                keepAwakeSince = Date()
                onStatusBarNeedsUpdate?()
                return true
            }
            return false
        } else {
            if keepAwakeAssertionID != 0 {
                IOPMAssertionRelease(keepAwakeAssertionID)
                keepAwakeAssertionID = 0
            }
            let wasEnabled = keepAwakeEnabled
            keepAwakeEnabled = false
            keepAwakeSince = nil
            if wasEnabled { onStatusBarNeedsUpdate?() }
            return true
        }
    }

    var keepAwakeHelpText: String {
        guard keepAwakeEnabled, let since = keepAwakeSince else {
            return "一键防止屏幕与系统休眠"
        }
        let mins = max(Int(Date().timeIntervalSince(since) / 60), 0)
        if mins < 1 { return "防休眠已开启（不到 1 分钟）· 点击关闭" }
        if mins < 60 { return "防休眠已开启 \(mins) 分钟 · 点击关闭" }
        return "防休眠已开启 \(mins / 60) 小时 \(mins % 60) 分 · 点击关闭"
    }

    /// 休眠唤醒后重建基线，避免睡眠时长或硬件重置造成的速率尖刺。
    func resetBaselines() {
        prevPerInterface.removeAll()
        prevTimestamp = nil
        prevPerDisk.removeAll()
        prevDiskTimestamp = nil
        prevCPUTicks = nil
    }

    func refreshTokenFlow(force: Bool = false) {
        guard isRunning else { return }
        HKTokenFlowMonitor.shared.fetchIfNeeded(force: force, minInterval: 3.0) { [weak self] snap in
            guard let self, self.isRunning else { return }
            self.tokenFlow = snap
            self.onStatusBarNeedsUpdate?()
        }
    }

    func refreshStudioDetail(force: Bool = false) {
        guard isRunning else { return }
        HKTokenFlowMonitor.shared.fetchHostDetail(node: "studio", force: force, minInterval: 3.0) { [weak self] snap in
            guard let self, self.isRunning, let snap else { return }
            self.studioDetail = snap
        }
    }

    func refreshFullSnapshot(publish: Bool = true) {
        guard isRunning else {
            if publish {
                HKModuleManager.shared.onSystemInfoSnapshot?(disabledSnapshotDictionary())
            }
            return
        }
        sampleDiskIO()
        sampleCPUAndMemory()
        sampleGPUAndThermals()
        sampleDiskAndBattery()
        sampleNetworkInfo()
        if publish {
            HKModuleManager.shared.onSystemInfoSnapshot?(snapshotDictionary())
        }
    }

    func disabledSnapshotDictionary() -> [String: Any] {
        [
            "enabled": false,
            "ts": Int(Date().timeIntervalSince1970 * 1000),
            "modules": HKModuleManager.shared.modulesPayload(),
        ]
    }

    func snapshotDictionary() -> [String: Any] {
        guard isRunning else { return disabledSnapshotDictionary() }
        var dict: [String: Any] = [
            "enabled": true,
            "ts": Int(Date().timeIntervalSince1970 * 1000),
            "host": ProcessInfo.processInfo.hostName,
            "net_down_bps": Int64(downloadBps.rounded()),
            "net_up_bps": Int64(uploadBps.rounded()),
            "net_peak_down_bps": Int64(peakDownBps.rounded()),
            "net_peak_up_bps": Int64(peakUpBps.rounded()),
            "net_session_down_bytes": sessionDownBytes,
            "net_session_up_bytes": sessionUpBytes,
            "net_interface": primaryInterface,
            "local_ip": localIP,
            "cpu_pct": round(cpuUsage * 10) / 10,
            "cpu_user_pct": round(cpuUser * 10) / 10,
            "cpu_sys_pct": round(cpuSystem * 10) / 10,
            "load_1m": round(loadAvg1m * 100) / 100,
            "load_5m": round(loadAvg5m * 100) / 100,
            "gpu_pct": round(gpuUsage * 10) / 10,
            "gpu_mem_mb": Int(gpuMemMB.rounded()),
            "mem_used_gb": round(memUsedGB * 100) / 100,
            "mem_app_gb": round(memAppGB * 100) / 100,
            "mem_wired_gb": round(memWiredGB * 100) / 100,
            "mem_compressed_gb": round(memCompressedGB * 100) / 100,
            "swap_used_gb": round(swapUsedGB * 100) / 100,
            "mem_total_gb": round(memTotalGB * 100) / 100,
            "mem_pct": memTotalGB > 0 ? round((memUsedGB / memTotalGB) * 1000) / 10 : 0,
            "mem_pressure": memPressureText,
            "disk_free_gb": round(diskFreeGB * 10) / 10,
            "disk_total_gb": round(diskTotalGB * 10) / 10,
            "disk_read_bps": Int64(diskReadBps.rounded()),
            "disk_write_bps": Int64(diskWriteBps.rounded()),
            "disk_peak_write_bps": Int64(peakDiskWriteBps.rounded()),
            "token_flow": tokenFlow.toDictionary(),
            "modules": HKModuleManager.shared.modulesPayload(),
        ]
        if let t = cpuTempC { dict["cpu_temp_c"] = round(t * 10) / 10 }
        if let t = gpuTempC { dict["gpu_temp_c"] = round(t * 10) / 10 }
        if !fanRPMs.isEmpty { dict["fan_rpms"] = fanRPMs }
        if let w = systemPowerW { dict["system_power_w"] = round(w * 10) / 10 }
        if hasBattery {
            dict["battery_pct"] = batteryPercent
            dict["battery_charging"] = batteryCharging
            dict["battery_external"] = batteryExternalConnected
            if let h = batteryHealthPct { dict["battery_health_pct"] = h }
            if let c = batteryCycleCount { dict["battery_cycles"] = c }
            if let bt = batteryTempC { dict["battery_temp_c"] = round(bt * 10) / 10 }
            if let aw = adapterWatts { dict["adapter_watts"] = aw }
            if let bw = batteryPowerW { dict["battery_power_w"] = round(bw * 10) / 10 }
        }
        return dict
    }

    // MARK: - 可单测的核心纯算法

    /// 按接口做差分：
    /// - `interfaces == nil` 表示读取失败，跳过本轮且不污染基线与速率；
    /// - 新出现或计数回落的接口只建立基线，不把历史总量算进本轮增量。
    func ingestNetworkSample(interfaces: [String: HKInterfaceBytes]?, timestamp: TimeInterval) {
        guard let current = interfaces else { return }
        guard let prevTs = prevTimestamp else {
            prevPerInterface = current
            prevTimestamp = timestamp
            return
        }
        let dt = timestamp - prevTs
        guard dt >= 0.2 else { return }

        var dIn: UInt64 = 0
        var dOut: UInt64 = 0
        for (name, cur) in current {
            if let old = prevPerInterface[name] {
                if cur.inBytes >= old.inBytes {
                    dIn &+= (cur.inBytes - old.inBytes)
                }
                if cur.outBytes >= old.outBytes {
                    dOut &+= (cur.outBytes - old.outBytes)
                }
            }
            // 新加入的接口（old == nil）仅记录基线，本轮贡献 0
        }

        prevPerInterface = current
        prevTimestamp = timestamp

        let down = Double(dIn) / dt
        let up = Double(dOut) / dt
        downloadBps = down
        uploadBps = up
        sessionDownBytes &+= dIn
        sessionUpBytes &+= dOut
        if down > peakDownBps { peakDownBps = down }
        if up > peakUpBps { peakUpBps = up }

        downHistory.append(down)
        if downHistory.count > 60 { downHistory.removeFirst(downHistory.count - 60) }
        upHistory.append(up)
        if upHistory.count > 60 { upHistory.removeFirst(upHistory.count - 60) }
    }

    /// 按存储驱动实例做 64 位磁盘读写差分（跳过失败轮次与新挂载卷的历史总量）。
    func ingestDiskSample(devices: [UInt64: HKDiskBytes]?, timestamp: TimeInterval) {
        guard let current = devices else { return }
        guard let prevTs = prevDiskTimestamp else {
            prevPerDisk = current
            prevDiskTimestamp = timestamp
            return
        }
        let dt = timestamp - prevTs
        guard dt >= 0.2 else { return }

        var dRead: UInt64 = 0
        var dWrite: UInt64 = 0
        for (devID, cur) in current {
            if let old = prevPerDisk[devID] {
                if cur.readBytes >= old.readBytes { dRead &+= (cur.readBytes - old.readBytes) }
                if cur.writeBytes >= old.writeBytes { dWrite &+= (cur.writeBytes - old.writeBytes) }
            }
        }
        prevPerDisk = current
        prevDiskTimestamp = timestamp

        let rBps = Double(dRead) / dt
        let wBps = Double(dWrite) / dt
        diskReadBps = rBps
        diskWriteBps = wBps
        if wBps > peakDiskWriteBps { peakDiskWriteBps = wBps }
    }

    /// 先在 UInt32 空间做环绕减法，再拓宽为 UInt64，彻底避免 32 位 tick 回绕产生错误占用率。
    static func computeCPUUsage(prev: HKCPUTicks, current: HKCPUTicks) -> (total: Double, user: Double, system: Double)? {
        let du = UInt64(current.user &- prev.user)
        let ds = UInt64(current.system &- prev.system)
        let di = UInt64(current.idle &- prev.idle)
        let dn = UInt64(current.nice &- prev.nice)
        let sum = Double(du + ds + di + dn)
        guard sum > 0 else { return nil }
        let userPct = Double(du + dn) / sum * 100.0
        let sysPct = Double(ds) / sum * 100.0
        return (min(max(userPct + sysPct, 0), 100), userPct, sysPct)
    }

    /// 先拓宽为 Int64 再扣减 purgeable，彻底避免无符号下溢触发 Swift trap。
    static func computeUsedMemoryBytes(
        internalPages: UInt64,
        purgeablePages: UInt64,
        wiredPages: UInt64,
        compressedPages: UInt64,
        pageSize: UInt64
    ) -> UInt64 {
        let appPages = max(Int64(internalPages) - Int64(purgeablePages), 0)
        let totalPages = UInt64(appPages) &+ wiredPages &+ compressedPages
        return totalPages &* pageSize
    }

    // MARK: - 定时与唤醒

    private func observeSystemWake() {
        if let obs = wakeObserver {
            NSWorkspace.shared.notificationCenter.removeObserver(obs)
        }
        wakeObserver = NSWorkspace.shared.notificationCenter.addObserver(
            forName: NSWorkspace.didWakeNotification,
            object: nil,
            queue: .main
        ) { [weak self] _ in
            self?.resetBaselines()
            self?.downloadBps = 0
            self?.uploadBps = 0
        }
    }

    private func restartTimer() {
        timer?.invalidate()
        let t = Timer(timeInterval: refreshInterval, repeats: true) { [weak self] _ in
            self?.tick()
        }
        t.tolerance = refreshInterval * 0.15
        RunLoop.main.add(t, forMode: .common)
        timer = t
    }

    /// 供灵动岛展开时保持 Token / 费用数据实时刷新，平时收起零开销
    var isNotchExpanded = false {
        didSet {
            if isNotchExpanded && isRunning {
                refreshTokenFlow(force: false)
            }
        }
    }

    private func tick() {
        tickCount += 1
        sampleNetworkBytes()
        if isPopoverOpen {
            sampleDiskIO()
            sampleCPUAndMemory()
            sampleGPUAndThermals()
            refreshTokenFlow(force: false)
            if isStudioDetailNeeded {
                refreshStudioDetail(force: false)
            }
            if isProcessTabActive {
                refreshTopProcesses(force: false)
            }
            if tickCount % 5 == 0 {
                sampleDiskAndBattery()
                sampleNetworkInfo()
            }
        } else {
            if displayMode == .networkAndCPU {
                sampleCPUAndMemory()
            } else if displayMode.needsTokenFlow || isNotchExpanded {
                refreshTokenFlow(force: false)
            }
        }
        onStatusBarNeedsUpdate?()
    }

    func readDiskIOBytes() -> [UInt64: HKDiskBytes]? {
        guard let match = IOServiceMatching("IOBlockStorageDriver") else { return nil }
        var iter: io_iterator_t = 0
        guard IOServiceGetMatchingServices(kIOMainPortDefault, match, &iter) == KERN_SUCCESS else { return nil }
        defer { IOObjectRelease(iter) }

        var result: [UInt64: HKDiskBytes] = [:]
        while case let svc = IOIteratorNext(iter), svc != 0 {
            defer { IOObjectRelease(svc) }
            var entryID: UInt64 = 0
            IORegistryEntryGetRegistryEntryID(svc, &entryID)
            var props: Unmanaged<CFMutableDictionary>?
            if IORegistryEntryCreateCFProperties(svc, &props, kCFAllocatorDefault, 0) == KERN_SUCCESS,
               let dict = props?.takeRetainedValue() as? [String: Any],
               let stats = dict["Statistics"] as? [String: Any] {
                let r = (stats["Bytes (Read)"] as? NSNumber)?.uint64Value ?? 0
                let w = (stats["Bytes (Write)"] as? NSNumber)?.uint64Value ?? 0
                result[entryID] = HKDiskBytes(readBytes: r, writeBytes: w)
            }
        }
        return result
    }

    private func sampleDiskIO() {
        ingestDiskSample(devices: readDiskIOBytes(), timestamp: Date().timeIntervalSinceReferenceDate)
    }

    // MARK: - Darwin 原生采集

    func readPhysicalNetworkBytes() -> [String: HKInterfaceBytes]? {
        var mib: [Int32] = [CTL_NET, PF_ROUTE, 0, 0, NET_RT_IFLIST2, 0]
        var len: size_t = 0
        guard sysctl(&mib, UInt32(mib.count), nil, &len, nil, 0) == 0, len > 0 else { return nil }
        var buffer = [UInt8](repeating: 0, count: len)
        guard sysctl(&mib, UInt32(mib.count), &buffer, &len, nil, 0) == 0 else { return nil }

        var result: [String: HKInterfaceBytes] = [:]
        buffer.withUnsafeBytes { raw in
            var offset = 0
            let commonHeaderSize = 4 // u_short msglen + u_char version + u_char type
            let hdr2Size = MemoryLayout<if_msghdr2>.size
            while offset + commonHeaderSize <= len {
                let msgLen = Int(raw.loadUnaligned(fromByteOffset: offset, as: UInt16.self))
                let version = raw.loadUnaligned(fromByteOffset: offset + 2, as: UInt8.self)
                let msgType = raw.loadUnaligned(fromByteOffset: offset + 3, as: UInt8.self)
                guard msgLen >= commonHeaderSize, offset + msgLen <= len else { break }

                if version == UInt8(RTM_VERSION),
                   msgType == UInt8(RTM_IFINFO2),
                   msgLen >= hdr2Size {
                    let msg2 = raw.loadUnaligned(fromByteOffset: offset, as: if_msghdr2.self)
                    let flags = msg2.ifm_flags
                    let up = (flags & IFF_UP) != 0 && (flags & IFF_RUNNING) != 0
                    let lo = (flags & IFF_LOOPBACK) != 0
                    if up && !lo {
                        var nameBuf = [CChar](repeating: 0, count: Int(IF_NAMESIZE))
                        if if_indextoname(UInt32(msg2.ifm_index), &nameBuf) != nil {
                            let name = String(cString: nameBuf)
                            if name.hasPrefix("en") {
                                result[name] = HKInterfaceBytes(
                                    inBytes: msg2.ifm_data.ifi_ibytes,
                                    outBytes: msg2.ifm_data.ifi_obytes
                                )
                            }
                        }
                    }
                }
                offset += msgLen
            }
        }
        return result
    }

    private func sampleNetworkBytes() {
        let now = Date().timeIntervalSinceReferenceDate
        ingestNetworkSample(interfaces: readPhysicalNetworkBytes(), timestamp: now)
    }

    private func sampleCPUAndMemory() {
        var loadInfo = host_cpu_load_info()
        var count = mach_msg_type_number_t(MemoryLayout<host_cpu_load_info>.size / MemoryLayout<integer_t>.size)
        let kerr = withUnsafeMutablePointer(to: &loadInfo) {
            $0.withMemoryRebound(to: integer_t.self, capacity: Int(count)) {
                host_statistics(mach_host_self(), HOST_CPU_LOAD_INFO, $0, &count)
            }
        }
        if kerr == KERN_SUCCESS {
            let cur = HKCPUTicks(
                user: loadInfo.cpu_ticks.0,
                system: loadInfo.cpu_ticks.1,
                idle: loadInfo.cpu_ticks.2,
                nice: loadInfo.cpu_ticks.3
            )
            if let prev = prevCPUTicks, let res = Self.computeCPUUsage(prev: prev, current: cur) {
                cpuUsage = res.total
                cpuUser = res.user
                cpuSystem = res.system
            }
            prevCPUTicks = cur
        }

        var loads = [Double](repeating: 0, count: 3)
        if getloadavg(&loads, 3) >= 2 {
            loadAvg1m = loads[0]
            loadAvg5m = loads[1]
        }

        var vmStats = vm_statistics64()
        var vmCount = mach_msg_type_number_t(MemoryLayout<vm_statistics64>.size / MemoryLayout<integer_t>.size)
        let vmErr = withUnsafeMutablePointer(to: &vmStats) {
            $0.withMemoryRebound(to: integer_t.self, capacity: Int(vmCount)) {
                host_statistics64(mach_host_self(), HOST_VM_INFO64, $0, &vmCount)
            }
        }
        if vmErr == KERN_SUCCESS {
            var pageSize: vm_size_t = 0
            host_page_size(mach_host_self(), &pageSize)
            let ps = UInt64(pageSize)
            let appPages = UInt64(max(Int64(vmStats.internal_page_count) - Int64(vmStats.purgeable_count), 0))
            let wiredPages = UInt64(vmStats.wire_count)
            let compPages = UInt64(vmStats.compressor_page_count)
            let used = Self.computeUsedMemoryBytes(
                internalPages: UInt64(vmStats.internal_page_count),
                purgeablePages: UInt64(vmStats.purgeable_count),
                wiredPages: wiredPages,
                compressedPages: compPages,
                pageSize: ps
            )
            memUsedGB = Double(used) / 1_073_741_824.0
            memAppGB = Double(appPages &* ps) / 1_073_741_824.0
            memWiredGB = Double(wiredPages &* ps) / 1_073_741_824.0
            memCompressedGB = Double(compPages &* ps) / 1_073_741_824.0
        }

        // Swap 交换区占用（xsw_usage）
        var swap = xsw_usage()
        var swapSize = MemoryLayout<xsw_usage>.size
        if sysctlbyname("vm.swapusage", &swap, &swapSize, nil, 0) == 0 {
            swapUsedGB = Double(swap.xsu_used) / 1_073_741_824.0
        }

        // 读取系统真实的内核内存压力等级（1=正常，2=警告，4=紧急）
        var level: Int32 = 1
        var levelSize = MemoryLayout<Int32>.size
        if sysctlbyname("kern.memorystatus_vm_pressure_level", &level, &levelSize, nil, 0) == 0 {
            switch level {
            case 4: memPressureText = "紧张"
            case 2: memPressureText = "偏高"
            default: memPressureText = "正常"
            }
        }
    }

    func readGPUStats() -> (utilization: Double, inUseMB: Double)? {
        guard let match = IOServiceMatching("IOAccelerator") else { return nil }
        var iter: io_iterator_t = 0
        guard IOServiceGetMatchingServices(kIOMainPortDefault, match, &iter) == KERN_SUCCESS else { return nil }
        defer { IOObjectRelease(iter) }

        var maxUtil: Double?
        var maxMemMB: Double = 0
        while case let svc = IOIteratorNext(iter), svc != 0 {
            defer { IOObjectRelease(svc) }
            var props: Unmanaged<CFMutableDictionary>?
            if IORegistryEntryCreateCFProperties(svc, &props, kCFAllocatorDefault, 0) == KERN_SUCCESS,
               let dict = props?.takeRetainedValue() as? [String: Any],
               let stats = dict["PerformanceStatistics"] as? [String: Any] {
                if let util = (stats["Device Utilization %"] as? NSNumber)?.doubleValue {
                    maxUtil = max(maxUtil ?? 0, min(max(util, 0), 100))
                }
                if let bytes = (stats["In use system memory"] as? NSNumber)?.doubleValue {
                    maxMemMB = max(maxMemMB, bytes / 1_048_576.0)
                }
            }
        }
        guard let u = maxUtil else { return nil }
        return (u, maxMemMB)
    }

    private func sampleGPUAndThermals() {
        if let gpu = readGPUStats() {
            gpuUsage = gpu.utilization
            gpuMemMB = gpu.inUseMB
        }
        let smc = HKHardwareSensors.readSMCSnapshot()
        if let t = (smc["cpu_temp_c"] as? NSNumber)?.doubleValue { cpuTempC = t }
        if let t = (smc["gpu_temp_c"] as? NSNumber)?.doubleValue { gpuTempC = t }
        if let rpms = smc["fan_rpms"] as? [NSNumber] {
            fanRPMs = rpms.map(\.intValue)
        }
        if let w = (smc["system_power_w"] as? NSNumber)?.doubleValue { systemPowerW = w }
    }

    func refreshTopProcesses(force: Bool = false) {
        let now = Date()
        if processFetchInFlight || (!force && now.timeIntervalSince(lastProcessFetchAt) < 2.0) { return }
        processFetchInFlight = true
        lastProcessFetchAt = now
        let mode = processSortMode

        processQueue.async { [weak self] in
            let flag = (mode == .cpu) ? "-Arco" : "-Amo"
            let proc = Process()
            proc.executableURL = URL(fileURLWithPath: "/bin/ps")
            proc.arguments = [flag, "pid,pcpu,rss,comm"]
            let pipe = Pipe()
            proc.standardOutput = pipe
            proc.standardError = FileHandle.nullDevice
            var parsed: [HKProcessSample] = []
            do {
                try proc.run()
                let data = pipe.fileHandleForReading.readDataToEndOfFile()
                proc.waitUntilExit()
                if proc.terminationStatus == 0, let text = String(data: data, encoding: .utf8) {
                    parsed = Self.parseProcessLines(text, sortBy: mode, limit: 8)
                }
            } catch {}

            DispatchQueue.main.async {
                guard let self else { return }
                self.processFetchInFlight = false
                if !parsed.isEmpty {
                    self.topProcesses = parsed
                }
            }
        }
    }

    /// 解析 `ps -Arco pid,pcpu,rss,comm` 输出，剔除 ps 自身并做进程名清洗。
    static func parseProcessLines(_ output: String, sortBy: HKProcessSortMode, limit: Int = 8) -> [HKProcessSample] {
        var rows: [HKProcessSample] = []
        for rawLine in output.split(whereSeparator: \.isNewline).dropFirst() {
            let trimmed = rawLine.trimmingCharacters(in: .whitespaces)
            guard !trimmed.isEmpty else { continue }
            let parts = trimmed.split(maxSplits: 3, omittingEmptySubsequences: true, whereSeparator: \.isWhitespace)
            guard parts.count == 4,
                  let pid = Int32(parts[0]),
                  let cpu = Double(parts[1]),
                  let rssKB = Double(parts[2]) else { continue }
            let rawName = String(parts[3])
            let base = (rawName as NSString).lastPathComponent
            if base == "ps" || base == "kernel_task" { continue }
            rows.append(HKProcessSample(
                pid: pid,
                name: base,
                cpuPercent: max(cpu, 0),
                memoryMB: max(rssKB / 1024.0, 0)
            ))
        }
        switch sortBy {
        case .cpu:
            rows.sort { $0.cpuPercent > $1.cpuPercent }
        case .memory:
            rows.sort { $0.memoryMB > $1.memoryMB }
        }
        return Array(rows.prefix(limit))
    }

    private func sampleDiskAndBattery() {
        let rootURL = URL(fileURLWithPath: "/")
        if let vals = try? rootURL.resourceValues(forKeys: [.volumeAvailableCapacityForImportantUsageKey, .volumeTotalCapacityKey]) {
            if let free = vals.volumeAvailableCapacityForImportantUsage {
                diskFreeGB = Double(free) / 1_000_000_000.0
            }
            if let total = vals.volumeTotalCapacity {
                diskTotalGB = Double(total) / 1_000_000_000.0
            }
        }

        guard let info = IOPSCopyPowerSourcesInfo()?.takeRetainedValue(),
              let list = IOPSCopyPowerSourcesList(info)?.takeRetainedValue() as? [CFTypeRef],
              !list.isEmpty else {
            hasBattery = false
            return
        }
        for ps in list {
            if let desc = IOPSGetPowerSourceDescription(info, ps)?.takeUnretainedValue() as? [String: Any],
               let cap = desc[kIOPSCurrentCapacityKey as String] as? Int,
               let maxCap = desc[kIOPSMaxCapacityKey as String] as? Int,
               maxCap > 0 {
                hasBattery = true
                batteryPercent = min(max(Int(round(Double(cap) / Double(maxCap) * 100.0)), 0), 100)
                batteryCharging = (desc[kIOPSIsChargingKey as String] as? Bool) ?? false
                if let timeRem = desc[kIOPSTimeToEmptyKey as String] as? Int, timeRem > 0, timeRem < 6000 {
                    batteryTimeRemainingMin = timeRem
                } else {
                    batteryTimeRemainingMin = nil
                }
                sampleSmartBatteryDetails()
                return
            }
        }
        hasBattery = false
    }

    private func sampleSmartBatteryDetails() {
        let svc = IOServiceGetMatchingService(kIOMainPortDefault, IOServiceMatching("AppleSmartBattery"))
        guard svc != 0 else { return }
        defer { IOObjectRelease(svc) }
        var props: Unmanaged<CFMutableDictionary>?
        guard IORegistryEntryCreateCFProperties(svc, &props, kCFAllocatorDefault, 0) == KERN_SUCCESS,
              let dict = props?.takeRetainedValue() as? [String: Any] else { return }

        batteryExternalConnected = (dict["ExternalConnected"] as? Bool) ?? batteryCharging
        if let cycles = (dict["CycleCount"] as? NSNumber)?.intValue, cycles >= 0 {
            batteryCycleCount = cycles
        }
        if let tempRaw = (dict["Temperature"] as? NSNumber)?.doubleValue, tempRaw > 0 {
            batteryTempC = tempRaw / 100.0
        }
        if let adapter = dict["AdapterDetails"] as? [String: Any],
           let watts = (adapter["Watts"] as? NSNumber)?.intValue, watts > 0 {
            adapterWatts = watts
        } else if !batteryExternalConnected {
            adapterWatts = nil
        }
        let designCap = (dict["DesignCapacity"] as? NSNumber)?.doubleValue
            ?? ((dict["BatteryData"] as? [String: Any])?["DesignCapacity"] as? NSNumber)?.doubleValue
        let rawMax = (dict["AppleRawMaxCapacity"] as? NSNumber)?.doubleValue
            ?? ((dict["BatteryData"] as? [String: Any])?["AppleRawMaxCapacity"] as? NSNumber)?.doubleValue
        if let d = designCap, let m = rawMax, d > 0, m > 0 {
            batteryHealthPct = min(max(Int(round(m / d * 100.0)), 1), 100)
        }
        if let mv = (dict["Voltage"] as? NSNumber)?.doubleValue,
           let ma = (dict["InstantAmperage"] as? NSNumber)?.doubleValue {
            let w = abs(mv * ma) / 1_000_000.0
            batteryPowerW = w >= 0.1 ? w : nil
        }
    }

    private func sampleNetworkInfo() {
        var primaryIf = "en0"
        if let store = SCDynamicStoreCreate(nil, "HakoniwaSystemMonitor" as CFString, nil, nil),
           let dict = SCDynamicStoreCopyValue(store, "State:/Network/Global/IPv4" as CFString) as? [String: Any],
           let iface = dict["PrimaryInterface"] as? String {
            primaryIf = iface
        }
        primaryInterface = (primaryIf == "en0") ? "Wi-Fi" : primaryIf

        var foundIP = "—"
        var ifaddr: UnsafeMutablePointer<ifaddrs>?
        if getifaddrs(&ifaddr) == 0, let first = ifaddr {
            defer { freeifaddrs(first) }
            var ptr: UnsafeMutablePointer<ifaddrs>? = first
            while let cur = ptr {
                let iface = cur.pointee
                if let addr = iface.ifa_addr, addr.pointee.sa_family == UInt8(AF_INET) {
                    if String(cString: iface.ifa_name) == primaryIf {
                        var host = [CChar](repeating: 0, count: Int(NI_MAXHOST))
                        if getnameinfo(addr, socklen_t(addr.pointee.sa_len), &host, socklen_t(host.count), nil, 0, NI_NUMERICHOST) == 0 {
                            foundIP = String(cString: host)
                            break
                        }
                    }
                }
                ptr = iface.ifa_next
            }
        }
        localIP = foundIP
    }

    static func compactSpeed(_ bps: Double) -> String {
        if bps < 1024 { return "0K" }
        if bps < 100 * 1024 { return String(format: "%.1fK", bps / 1024.0) }
        if bps < 1024 * 1024 { return String(format: "%.0fK", bps / 1024.0) }
        if bps < 100 * 1024 * 1024 { return String(format: "%.1fM", bps / 1_048_576.0) }
        if bps < 1024 * 1024 * 1024 { return String(format: "%.0fM", bps / 1_048_576.0) }
        return String(format: "%.1fG", bps / 1_073_741_824.0)
    }

    static func splitSpeed(_ bps: Double) -> HKSpeedParts {
        if bps < 1024 { return HKSpeedParts(value: "0", unit: "KB/s") }
        if bps < 10 * 1024 { return HKSpeedParts(value: String(format: "%.1f", bps / 1024.0), unit: "KB/s") }
        if bps < 1024 * 1024 { return HKSpeedParts(value: String(format: "%.0f", bps / 1024.0), unit: "KB/s") }
        if bps < 100 * 1024 * 1024 { return HKSpeedParts(value: String(format: "%.2f", bps / 1_048_576.0), unit: "MB/s") }
        if bps < 1024 * 1024 * 1024 { return HKSpeedParts(value: String(format: "%.1f", bps / 1_048_576.0), unit: "MB/s") }
        return HKSpeedParts(value: String(format: "%.2f", bps / 1_073_741_824.0), unit: "GB/s")
    }

    static func formatBytes(_ bytes: UInt64) -> String {
        let d = Double(bytes)
        if d < 1_048_576 { return String(format: "%.0f KB", d / 1024.0) }
        if d < 1_073_741_824 { return String(format: "%.1f MB", d / 1_048_576.0) }
        return String(format: "%.2f GB", d / 1_073_741_824.0)
    }
}

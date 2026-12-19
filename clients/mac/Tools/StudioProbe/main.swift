import Foundation
import Darwin
import IOKit
import SystemConfiguration

// MARK: - Darwin Native Sampler (Mac Studio High-Frequency Probe)

struct InterfaceBytes {
    let inBytes: UInt64
    let outBytes: UInt64
}

struct DiskBytes {
    let readBytes: UInt64
    let writeBytes: UInt64
}

struct CPUTicks {
    let user: UInt32
    let system: UInt32
    let idle: UInt32
    let nice: UInt32
}

struct ProcessItem {
    let pid: Int32
    let name: String
    let cpuPct: Double
    let memMB: Double

    func toDict() -> [String: Any] {
        [
            "pid": pid,
            "name": name,
            "cpu_pct": (cpuPct * 10).rounded() / 10,
            "mem_mb": (memMB * 10).rounded() / 10,
        ]
    }
}

final class StudioSampler {
    private var prevNet: [String: InterfaceBytes] = [:]
    private var prevNetTs: TimeInterval?
    private var prevDisk: [UInt64: DiskBytes] = [:]
    private var prevDiskTs: TimeInterval?
    private var prevCPU: CPUTicks?

    private var cachedServices: [String: Any] = [:]
    private var lastServicesAt: TimeInterval = 0
    private var cachedProcesses: [String: [[String: Any]]] = [:]
    private var lastProcessesAt: TimeInterval = 0

    private let memTotalGB = Double(ProcessInfo.processInfo.physicalMemory) / 1_073_741_824.0
    private let chipName: String = {
        var size: size_t = 0
        if sysctlbyname("machdep.cpu.brand_string", nil, &size, nil, 0) == 0, size > 0 {
            var buf = [CChar](repeating: 0, count: size)
            if sysctlbyname("machdep.cpu.brand_string", &buf, &size, nil, 0) == 0 {
                return String(cString: buf)
            }
        }
        return "Apple Silicon"
    }()

    func prime() {
        _ = sampleNet()
        _ = sampleDiskIO()
        _ = sampleCPU()
    }

    func sampleSnapshot(includeDetails: Bool = true) -> [String: Any] {
        let nowMs = Int64(Date().timeIntervalSince1970 * 1000)
        let nowMono = Date().timeIntervalSinceReferenceDate

        var metrics: [String: Any] = [
            "hostname": ProcessInfo.processInfo.hostName,
            "chip": chipName,
            "mem_total_gb": round2(memTotalGB),
        ]

        // 1. CPU & Load
        if let cpu = sampleCPU() {
            metrics["cpu_pct"] = round1(cpu.total)
            metrics["cpu_user_pct"] = round1(cpu.user)
            metrics["cpu_sys_pct"] = round1(cpu.system)
        }
        var loads = [Double](repeating: 0, count: 3)
        if getloadavg(&loads, 3) >= 2 {
            metrics["load_1m"] = round2(loads[0])
            metrics["load_5m"] = round2(loads[1])
        }

        // 2. GPU (IOAccelerator)
        if let gpu = readGPUStats() {
            metrics["gpu_pct"] = round1(gpu.util)
            metrics["gpu_mem_mb"] = Int(gpu.memMB.rounded())
        }

        // 3. SMC Thermals / Fans / System Power
        let smc = HKHardwareSensors.readSMCSnapshot()
        if let t = (smc["cpu_temp_c"] as? NSNumber)?.doubleValue { metrics["cpu_temp_c"] = round1(t) }
        if let t = (smc["gpu_temp_c"] as? NSNumber)?.doubleValue { metrics["gpu_temp_c"] = round1(t) }
        if let rpms = smc["fan_rpms"] as? [NSNumber] { metrics["fan_rpms"] = rpms.map(\.intValue) }
        if let w = (smc["system_power_w"] as? NSNumber)?.doubleValue { metrics["system_power_w"] = round1(w) }

        // 4. Memory / Swap / Pressure
        let mem = sampleMemory()
        metrics["mem_used_gb"] = round2(mem.usedGB)
        metrics["mem_app_gb"] = round2(mem.appGB)
        metrics["mem_wired_gb"] = round2(mem.wiredGB)
        metrics["mem_compressed_gb"] = round2(mem.compressedGB)
        metrics["swap_used_gb"] = round2(mem.swapGB)
        metrics["mem_pressure"] = mem.pressure
        if memTotalGB > 0 {
            metrics["mem_pct"] = round1(min(max(mem.usedGB / memTotalGB * 100.0, 0), 100))
        }

        // 5. Disk IO & Volumes
        let dio = sampleDiskIO()
        metrics["disk_read_bps"] = Int64(dio.readBps.rounded())
        metrics["disk_write_bps"] = Int64(dio.writeBps.rounded())
        let vols = sampleVolumes()
        if let first = vols.first {
            if let fg = first["free_gb"] as? Double { metrics["disk_free_gb"] = fg }
            if let tg = first["total_gb"] as? Double { metrics["disk_total_gb"] = tg }
            if let up = first["used_pct"] as? Double { metrics["disk_pct"] = up }
        }
        if !vols.isEmpty {
            metrics["volumes"] = vols
        }

        // 6. Network Speed & Interface
        let net = sampleNet()
        metrics["net_down_bps"] = Int64(net.downBps.rounded())
        metrics["net_up_bps"] = Int64(net.upBps.rounded())
        let netInfo = sampleNetworkInfo()
        metrics["net_interface"] = netInfo.iface
        metrics["local_ip"] = netInfo.ip

        // 7. Services & Top Processes (refresh every 6s)
        if includeDetails && (nowMono - lastServicesAt >= 6.0 || cachedServices.isEmpty) {
            cachedServices = sampleServices()
            lastServicesAt = nowMono
        }
        if includeDetails && (nowMono - lastProcessesAt >= 6.0 || cachedProcesses.isEmpty) {
            cachedProcesses = sampleTopProcesses()
            lastProcessesAt = nowMono
        }

        var payload: [String: Any] = [
            "node_id": "studio",
            "source": "studio-probe",
            "sampled_at_ms": nowMs,
            "metrics": metrics,
        ]
        if !cachedServices.isEmpty {
            payload["services"] = cachedServices
        }
        if !cachedProcesses.isEmpty {
            payload["processes"] = cachedProcesses
        }
        return payload
    }

    // MARK: - CPU / Memory / GPU

    private func sampleCPU() -> (total: Double, user: Double, system: Double)? {
        var info = host_cpu_load_info()
        var count = mach_msg_type_number_t(MemoryLayout<host_cpu_load_info>.size / MemoryLayout<integer_t>.size)
        let kerr = withUnsafeMutablePointer(to: &info) {
            $0.withMemoryRebound(to: integer_t.self, capacity: Int(count)) {
                host_statistics(mach_host_self(), HOST_CPU_LOAD_INFO, $0, &count)
            }
        }
        guard kerr == KERN_SUCCESS else { return nil }
        let cur = CPUTicks(
            user: info.cpu_ticks.0,
            system: info.cpu_ticks.1,
            idle: info.cpu_ticks.2,
            nice: info.cpu_ticks.3
        )
        defer { prevCPU = cur }
        guard let prev = prevCPU else { return nil }
        let du = UInt64(cur.user &- prev.user)
        let ds = UInt64(cur.system &- prev.system)
        let di = UInt64(cur.idle &- prev.idle)
        let dn = UInt64(cur.nice &- prev.nice)
        let sum = Double(du + ds + di + dn)
        guard sum > 0 else { return nil }
        let uPct = Double(du + dn) / sum * 100.0
        let sPct = Double(ds) / sum * 100.0
        return (min(max(uPct + sPct, 0), 100), uPct, sPct)
    }

    private func sampleMemory() -> (usedGB: Double, appGB: Double, wiredGB: Double, compressedGB: Double, swapGB: Double, pressure: String) {
        var vm = vm_statistics64()
        var count = mach_msg_type_number_t(MemoryLayout<vm_statistics64>.size / MemoryLayout<integer_t>.size)
        let err = withUnsafeMutablePointer(to: &vm) {
            $0.withMemoryRebound(to: integer_t.self, capacity: Int(count)) {
                host_statistics64(mach_host_self(), HOST_VM_INFO64, $0, &count)
            }
        }
        var usedGB = 0.0, appGB = 0.0, wiredGB = 0.0, compGB = 0.0
        if err == KERN_SUCCESS {
            var pageSize: vm_size_t = 0
            host_page_size(mach_host_self(), &pageSize)
            let ps = UInt64(pageSize)
            let appPages = UInt64(max(Int64(vm.internal_page_count) - Int64(vm.purgeable_count), 0))
            let wiredPages = UInt64(vm.wire_count)
            let compPages = UInt64(vm.compressor_page_count)
            let usedBytes = (appPages &+ wiredPages &+ compPages) &* ps
            usedGB = Double(usedBytes) / 1_073_741_824.0
            appGB = Double(appPages &* ps) / 1_073_741_824.0
            wiredGB = Double(wiredPages &* ps) / 1_073_741_824.0
            compGB = Double(compPages &* ps) / 1_073_741_824.0
        }
        var swap = xsw_usage()
        var swapSz = MemoryLayout<xsw_usage>.size
        var swapGB = 0.0
        if sysctlbyname("vm.swapusage", &swap, &swapSz, nil, 0) == 0 {
            swapGB = Double(swap.xsu_used) / 1_073_741_824.0
        }
        var level: Int32 = 1
        var lvlSz = MemoryLayout<Int32>.size
        var pressure = "正常"
        if sysctlbyname("kern.memorystatus_vm_pressure_level", &level, &lvlSz, nil, 0) == 0 {
            if level == 4 { pressure = "紧张" }
            else if level == 2 { pressure = "偏高" }
        }
        return (usedGB, appGB, wiredGB, compGB, swapGB, pressure)
    }

    private func readGPUStats() -> (util: Double, memMB: Double)? {
        guard let match = IOServiceMatching("IOAccelerator") else { return nil }
        var iter: io_iterator_t = 0
        guard IOServiceGetMatchingServices(kIOMainPortDefault, match, &iter) == KERN_SUCCESS else { return nil }
        defer { IOObjectRelease(iter) }

        var maxUtil: Double?
        var maxMemMB = 0.0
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

    // MARK: - Disk & Network

    private func sampleDiskIO() -> (readBps: Double, writeBps: Double) {
        let now = Date().timeIntervalSinceReferenceDate
        guard let match = IOServiceMatching("IOBlockStorageDriver") else { return (0, 0) }
        var iter: io_iterator_t = 0
        guard IOServiceGetMatchingServices(kIOMainPortDefault, match, &iter) == KERN_SUCCESS else { return (0, 0) }
        defer { IOObjectRelease(iter) }

        var current: [UInt64: DiskBytes] = [:]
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
                current[entryID] = DiskBytes(readBytes: r, writeBytes: w)
            }
        }
        guard let prevTs = prevDiskTs, now - prevTs >= 0.2 else {
            prevDisk = current
            prevDiskTs = now
            return (0, 0)
        }
        let dt = now - prevTs
        var dR: UInt64 = 0, dW: UInt64 = 0
        for (id, cur) in current {
            if let old = prevDisk[id] {
                if cur.readBytes >= old.readBytes { dR &+= (cur.readBytes - old.readBytes) }
                if cur.writeBytes >= old.writeBytes { dW &+= (cur.writeBytes - old.writeBytes) }
            }
        }
        prevDisk = current
        prevDiskTs = now
        return (Double(dR) / dt, Double(dW) / dt)
    }

    private func statVolume(name: String, path: String) -> [String: Any]? {
        var st = statfs()
        guard statfs(path, &st) == 0 else { return nil }
        let bsize = Double(st.f_bsize)
        let totalGB = Double(st.f_blocks) * bsize / 1_073_741_824.0
        let freeGB = Double(st.f_bavail) * bsize / 1_073_741_824.0
        guard totalGB > 1.0 else { return nil }
        let usedPct = min(max((totalGB - freeGB) / totalGB * 100.0, 0), 100)
        return [
            "name": name,
            "mount": path,
            "free_gb": round1(freeGB),
            "total_gb": round1(totalGB),
            "used_pct": round1(usedPct),
        ]
    }

    private func sampleVolumes() -> [[String: Any]] {
        var list: [[String: Any]] = []
        if let rootVol = statVolume(name: "内置盘", path: "/System/Volumes/Data")
            ?? statVolume(name: "内置盘", path: "/") {
            list.append(rootVol)
        }
        let fm = FileManager.default
        if let items = try? fm.contentsOfDirectory(atPath: "/Volumes") {
            for item in items.sorted() {
                if item == "Macintosh HD" || item == "Recovery" || item.hasPrefix(".") { continue }
                let full = "/Volumes/\(item)"
                // Skip tiny disk images (< 16 GB) like installers
                if let v = statVolume(name: item, path: full),
                   let tot = v["total_gb"] as? Double, tot >= 16.0 {
                    list.append(v)
                }
            }
        }
        return list
    }

    private func sampleNet() -> (downBps: Double, upBps: Double) {
        let now = Date().timeIntervalSinceReferenceDate
        var mib: [Int32] = [CTL_NET, PF_ROUTE, 0, 0, NET_RT_IFLIST2, 0]
        var len: size_t = 0
        guard sysctl(&mib, UInt32(mib.count), nil, &len, nil, 0) == 0, len > 0 else { return (0, 0) }
        var buf = [UInt8](repeating: 0, count: len)
        guard sysctl(&mib, UInt32(mib.count), &buf, &len, nil, 0) == 0 else { return (0, 0) }

        var current: [String: InterfaceBytes] = [:]
        buf.withUnsafeBytes { raw in
            var offset = 0
            let hdr2Size = MemoryLayout<if_msghdr2>.size
            while offset + 4 <= len {
                let msgLen = Int(raw.loadUnaligned(fromByteOffset: offset, as: UInt16.self))
                let version = raw.loadUnaligned(fromByteOffset: offset + 2, as: UInt8.self)
                let msgType = raw.loadUnaligned(fromByteOffset: offset + 3, as: UInt8.self)
                guard msgLen >= 4, offset + msgLen <= len else { break }
                if version == UInt8(RTM_VERSION), msgType == UInt8(RTM_IFINFO2), msgLen >= hdr2Size {
                    let msg2 = raw.loadUnaligned(fromByteOffset: offset, as: if_msghdr2.self)
                    let flags = msg2.ifm_flags
                    if (flags & IFF_UP) != 0 && (flags & IFF_RUNNING) != 0 && (flags & IFF_LOOPBACK) == 0 {
                        var nameBuf = [CChar](repeating: 0, count: Int(IF_NAMESIZE))
                        if if_indextoname(UInt32(msg2.ifm_index), &nameBuf) != nil {
                            let name = String(cString: nameBuf)
                            if name.hasPrefix("en") {
                                current[name] = InterfaceBytes(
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

        guard let prevTs = prevNetTs, now - prevTs >= 0.2 else {
            prevNet = current
            prevNetTs = now
            return (0, 0)
        }
        let dt = now - prevTs
        var dIn: UInt64 = 0, dOut: UInt64 = 0
        for (k, cur) in current {
            if let old = prevNet[k] {
                if cur.inBytes >= old.inBytes { dIn &+= (cur.inBytes - old.inBytes) }
                if cur.outBytes >= old.outBytes { dOut &+= (cur.outBytes - old.outBytes) }
            }
        }
        prevNet = current
        prevNetTs = now
        return (Double(dIn) / dt, Double(dOut) / dt)
    }

    private func sampleNetworkInfo() -> (iface: String, ip: String) {
        var primaryIf = "en0"
        if let store = SCDynamicStoreCreate(nil, "StudioProbe" as CFString, nil, nil),
           let dict = SCDynamicStoreCopyValue(store, "State:/Network/Global/IPv4" as CFString) as? [String: Any],
           let name = dict["PrimaryInterface"] as? String {
            primaryIf = name
        }
        var ip = "—"
        var ifaddr: UnsafeMutablePointer<ifaddrs>?
        if getifaddrs(&ifaddr) == 0, let first = ifaddr {
            defer { freeifaddrs(ifaddr) }
            var cur: UnsafeMutablePointer<ifaddrs>? = first
            while let ptr = cur {
                let flags = Int32(ptr.pointee.ifa_flags)
                if (flags & IFF_UP) != 0 && (flags & IFF_LOOPBACK) == 0,
                   let addr = ptr.pointee.ifa_addr,
                   addr.pointee.sa_family == UInt8(AF_INET) {
                    let ifName = String(cString: ptr.pointee.ifa_name)
                    if ifName == primaryIf || (ip == "—" && ifName.hasPrefix("en")) {
                        var host = [CChar](repeating: 0, count: Int(NI_MAXHOST))
                        if getnameinfo(addr, socklen_t(addr.pointee.sa_len), &host, socklen_t(host.count), nil, 0, NI_NUMERICHOST) == 0 {
                            ip = String(cString: host)
                            if ifName == primaryIf { break }
                        }
                    }
                }
                cur = ptr.pointee.ifa_next
            }
        }
        let label = primaryIf == "en0" ? "以太网" : (primaryIf.hasPrefix("en") ? "局域网" : primaryIf)
        return (label, ip)
    }

    // MARK: - Studio Services & Top Processes

    private func tcpCheck(port: UInt16, timeoutSec: Double = 0.35) -> Bool {
        let fd = socket(AF_INET, SOCK_STREAM, 0)
        guard fd >= 0 else { return false }
        defer { close(fd) }
        let flags = fcntl(fd, F_GETFL, 0)
        _ = fcntl(fd, F_SETFL, flags | O_NONBLOCK)
        var addr = sockaddr_in()
        addr.sin_len = UInt8(MemoryLayout<sockaddr_in>.size)
        addr.sin_family = sa_family_t(AF_INET)
        addr.sin_port = port.bigEndian
        addr.sin_addr = in_addr(s_addr: inet_addr("127.0.0.1"))
        let res = withUnsafePointer(to: &addr) {
            $0.withMemoryRebound(to: sockaddr.self, capacity: 1) {
                Darwin.connect(fd, $0, socklen_t(MemoryLayout<sockaddr_in>.size))
            }
        }
        if res == 0 { return true }
        if errno != EINPROGRESS { return false }
        var pfd = pollfd(fd: fd, events: Int16(POLLOUT), revents: 0)
        let pr = poll(&pfd, 1, Int32(timeoutSec * 1000))
        guard pr > 0 else { return false }
        var soErr: Int32 = 0
        var soLen = socklen_t(MemoryLayout<Int32>.size)
        getsockopt(fd, SOL_SOCKET, SO_ERROR, &soErr, &soLen)
        return soErr == 0
    }

    private func httpGetSync(_ urlStr: String, timeout: TimeInterval = 1.2) -> Data? {
        guard let url = URL(string: urlStr) else { return nil }
        var req = URLRequest(url: url, timeoutInterval: timeout)
        req.cachePolicy = .reloadIgnoringLocalCacheData
        let sem = DispatchSemaphore(value: 0)
        var outData: Data?
        let cfg = URLSessionConfiguration.ephemeral
        cfg.timeoutIntervalForRequest = timeout
        cfg.timeoutIntervalForResource = timeout
        let sess = URLSession(configuration: cfg)
        sess.dataTask(with: req) { data, resp, err in
            if err == nil, let http = resp as? HTTPURLResponse, http.statusCode == 200 {
                outData = data
            }
            sem.signal()
        }.resume()
        _ = sem.wait(timeout: .now() + timeout + 0.3)
        sess.invalidateAndCancel()
        return outData
    }

    private func sampleServices() -> [String: Any] {
        var services: [String: Any] = [:]

        // 1. Local LLM (llama-server :18895)
        let llmHealthy = httpGetSync("http://127.0.0.1:18895/health") != nil
        var busySlots = 0
        var totalSlots = 0
        if llmHealthy, let sdata = httpGetSync("http://127.0.0.1:18895/slots"),
           let arr = try? JSONSerialization.jsonObject(with: sdata) as? [[String: Any]] {
            totalSlots = arr.count
            for slot in arr {
                if (slot["is_processing"] as? Bool) == true {
                    busySlots += 1
                }
            }
        }
        let llmDetail: String
        if !llmHealthy {
            llmDetail = "离线"
        } else if totalSlots > 0 {
            llmDetail = busySlots > 0 ? "\(busySlots)/\(totalSlots) 推理中" : "0/\(totalSlots) 空闲"
        } else {
            llmDetail = "在线"
        }
        services["llm"] = [
            "name": "Qwen4-35B",
            "online": llmHealthy,
            "busy_slots": busySlots,
            "total_slots": totalSlots,
            "detail": llmDetail,
        ]

        // 2. Hakoniwa 7 services + PostgreSQL
        let targets: [(String, UInt16)] = [
            ("网关", 8890),
            ("核心", 8899),
            ("书箱", 8891),
            ("影厅", 8892),
            ("音栖", 8893),
            ("看图", 8894),
            ("邮件", 8895),
            ("PG", 5432),
        ]
        var okCount = 0
        var failed: [String] = []
        for (label, port) in targets {
            if tcpCheck(port: port) {
                okCount += 1
            } else {
                failed.append(label)
            }
        }
        services["hakoniwa"] = [
            "healthy": failed.isEmpty,
            "ok_count": okCount,
            "total_count": targets.count,
            "failed": failed,
        ]

        // 3. Kettu & Agent activity
        if let psText = runCommand("/bin/ps", ["-Ao", "command"]) {
            var workerOnline = false
            var agentCount = 0
            for raw in psText.split(whereSeparator: \.isNewline) {
                let line = String(raw)
                if line.contains("kettu_pickup") { workerOnline = true }
                if line.contains("/agy acp") || line.contains("codex app-server") || line.contains("claude --") {
                    agentCount += 1
                }
            }
            services["kettu"] = [
                "active_sessions": agentCount,
                "worker_online": workerOnline,
                "detail": workerOnline ? "\(agentCount) 路 Agent" : "Worker 离线",
            ]
        }

        return services
    }

    private func sampleTopProcesses() -> [String: [[String: Any]]] {
        guard let txt = runCommand("/bin/ps", ["-Axo", "pid,pcpu,rss,comm"]) else { return [:] }
        let all = parsePS(txt, limit: 2048)
        let byCPU = all.sorted { $0.cpuPct > $1.cpuPct }.prefix(8).map { $0.toDict() }
        let byMem = all.sorted { $0.memMB > $1.memMB }.prefix(8).map { $0.toDict() }
        return ["by_cpu": byCPU, "by_mem": byMem]
    }

    private func parsePS(_ text: String, limit: Int) -> [ProcessItem] {
        var items: [ProcessItem] = []
        for raw in text.split(whereSeparator: \.isNewline).dropFirst() {
            let trimmed = raw.trimmingCharacters(in: .whitespaces)
            guard !trimmed.isEmpty else { continue }
            let parts = trimmed.split(maxSplits: 3, omittingEmptySubsequences: true, whereSeparator: \.isWhitespace)
            guard parts.count == 4,
                  let pid = Int32(parts[0]),
                  let cpu = Double(parts[1]),
                  let rssKB = Double(parts[2]) else { continue }
            let base = (String(parts[3]) as NSString).lastPathComponent
            if base == "ps" || base == "kernel_task" || base == "hk-studio-probe" { continue }
            items.append(ProcessItem(pid: pid, name: base, cpuPct: max(cpu, 0), memMB: max(rssKB / 1024.0, 0)))
            if items.count >= limit { break }
        }
        return items
    }

    private func runCommand(_ path: String, _ args: [String]) -> String? {
        let p = Process()
        p.executableURL = URL(fileURLWithPath: path)
        p.arguments = args
        let pipe = Pipe()
        p.standardOutput = pipe
        p.standardError = FileHandle.nullDevice
        do {
            try p.run()
            let data = pipe.fileHandleForReading.readDataToEndOfFile()
            p.waitUntilExit()
            guard p.terminationStatus == 0 else { return nil }
            return String(data: data, encoding: .utf8)
        } catch {
            return nil
        }
    }

    /// Mirror latest real machine_samples from local Studio Postgres (home/WSL & oci) as fallback summaries.
    func readPostgresPeerNodes() -> [[String: Any]] {
        let psql = "/opt/homebrew/opt/postgresql@18/bin/psql"
        guard FileManager.default.isExecutableFile(atPath: psql) else { return [] }
        let sql = """
        SELECT DISTINCT ON (node_id)
          node_id,
          EXTRACT(EPOCH FROM sampled_at)::bigint * 1000 AS ts_ms,
          COALESCE(cpu_pct::text, ''),
          COALESCE(mem_pct::text, ''),
          COALESCE(mem_used_gb::text, ''),
          COALESCE(mem_total_gb::text, ''),
          COALESCE(gpu_pct::text, ''),
          COALESCE(vram_pct::text, ''),
          COALESCE(vram_used_gb::text, ''),
          COALESCE(vram_total_gb::text, ''),
          COALESCE(gpu_temp_c::text, ''),
          COALESCE(disk_pct::text, ''),
          COALESCE(load_1m::text, '')
        FROM machine_samples
        WHERE node_id IN ('home', 'oci')
        ORDER BY node_id, sampled_at DESC;
        """
        guard let out = runCommand(psql, ["-h", "127.0.0.1", "-p", "5432", "-U", "postgres", "-d", "hakoniwa", "-At", "-F", "|", "-c", sql]) else {
            return []
        }
        var nodes: [[String: Any]] = []
        for raw in out.split(whereSeparator: \.isNewline) {
            let cols = raw.split(separator: "|", omittingEmptySubsequences: false).map(String.init)
            guard cols.count >= 13, let tsMs = Int64(cols[1]) else { continue }
            let rawId = cols[0].trimmingCharacters(in: .whitespaces)
            let nid = (rawId == "home") ? "wsl" : rawId
            var m: [String: Any] = [:]
            if let v = Double(cols[2]) { m["cpu_pct"] = v }
            if let v = Double(cols[3]) { m["mem_pct"] = v }
            if let v = Double(cols[4]) { m["mem_used_gb"] = v }
            if let v = Double(cols[5]) { m["mem_total_gb"] = v }
            if let v = Double(cols[6]) { m["gpu_pct"] = v }
            if let v = Double(cols[7]) { m["vram_pct"] = v }
            if let v = Double(cols[8]) { m["vram_used_gb"] = v }
            if let v = Double(cols[9]) { m["vram_total_gb"] = v }
            if let v = Double(cols[10]) { m["gpu_temp_c"] = v }
            if let v = Double(cols[11]) { m["disk_pct"] = v }
            if let v = Double(cols[12]) { m["load_1m"] = v }
            if m.isEmpty { continue }
            nodes.append([
                "node_id": nid,
                "source": "hakoniwa-pg",
                "sampled_at_ms": tsMs,
                "if_newer": true,
                "metrics": m,
            ])
        }
        return nodes
    }

    private func round1(_ v: Double) -> Double { (v * 10.0).rounded() / 10.0 }
    private func round2(_ v: Double) -> Double { (v * 100.0).rounded() / 100.0 }
}

// MARK: - Uploader & CLI Entrypoint

func readToken(path: String) -> String? {
    let expanded = (path as NSString).expandingTildeInPath
    guard let raw = try? String(contentsOfFile: expanded, encoding: .utf8) else { return nil }
    let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
    return trimmed.isEmpty ? nil : trimmed
}

func postJSON(url: URL, token: String, payload: [String: Any], session: URLSession) -> (ok: Bool, status: Int) {
    guard let body = try? JSONSerialization.data(withJSONObject: payload) else { return (false, 0) }
    var req = URLRequest(url: url, timeoutInterval: 5.0)
    req.httpMethod = "POST"
    req.setValue("application/json", forHTTPHeaderField: "Content-Type")
    req.setValue("Bearer \(token)", forHTTPHeaderField: "Authorization")
    req.setValue("HakoniwaStudioProbe/1.0", forHTTPHeaderField: "User-Agent")
    req.httpBody = body

    let sem = DispatchSemaphore(value: 0)
    var code = 0
    var ok = false
    session.dataTask(with: req) { _, resp, err in
        if err == nil, let http = resp as? HTTPURLResponse {
            code = http.statusCode
            ok = (200..<300).contains(code)
        }
        sem.signal()
    }.resume()
    _ = sem.wait(timeout: .now() + 6.0)
    return (ok, code)
}

var endpointStr = "https://gateway.example.com/api/ingest/host-metrics"
var tokenPath = "~/.xiaoxia-migration/usage/ingest-token"
var intervalSec: Double = 3.0
var once = false

let args = CommandLine.arguments
var idx = 1
while idx < args.count {
    switch args[idx] {
    case "--endpoint":
        if idx + 1 < args.count { endpointStr = args[idx + 1]; idx += 1 }
    case "--token-file":
        if idx + 1 < args.count { tokenPath = args[idx + 1]; idx += 1 }
    case "--interval":
        if idx + 1 < args.count, let v = Double(args[idx + 1]), v >= 1.0 { intervalSec = v; idx += 1 }
    case "--once":
        once = true
    default:
        break
    }
    idx += 1
}

let sampler = StudioSampler()
sampler.prime()
Thread.sleep(forTimeInterval: 0.6)

if once {
    let snap = sampler.sampleSnapshot(includeDetails: true)
    let peers = sampler.readPostgresPeerNodes()
    let combined: [String: Any] = ["studio": snap, "peers": peers]
    if let data = try? JSONSerialization.data(withJSONObject: combined, options: [.prettyPrinted]),
       let str = String(data: data, encoding: .utf8) {
        print(str)
    }
    exit(0)
}

guard let endpointURL = URL(string: endpointStr) else {
    fputs("invalid endpoint: \(endpointStr)\n", stderr)
    exit(2)
}

let cfg = URLSessionConfiguration.ephemeral
cfg.timeoutIntervalForRequest = 5.0
cfg.timeoutIntervalForResource = 7.0
let session = URLSession(configuration: cfg)

var lastPeerSync: TimeInterval = 0
var consecutiveFailures = 0

while true {
    autoreleasepool {
        guard let token = readToken(path: tokenPath) else {
            fputs("missing ingest token at \(tokenPath)\n", stderr)
            Thread.sleep(forTimeInterval: 10.0)
            return
        }
        let snap = sampler.sampleSnapshot(includeDetails: true)
        var nodesPayload: [[String: Any]] = [snap]

        let nowMono = Date().timeIntervalSinceReferenceDate
        if nowMono - lastPeerSync >= 30.0 {
            let peers = sampler.readPostgresPeerNodes()
            nodesPayload.append(contentsOf: peers)
            lastPeerSync = nowMono
        }

        let res = postJSON(url: endpointURL, token: token, payload: ["nodes": nodesPayload], session: session)
        if res.ok {
            if consecutiveFailures > 0 {
                fputs("[studio-probe] recovered (HTTP \(res.status))\n", stderr)
            }
            consecutiveFailures = 0
        } else {
            consecutiveFailures += 1
            if consecutiveFailures == 1 || consecutiveFailures % 10 == 0 {
                fputs("[studio-probe] upload failed (HTTP \(res.status), streak=\(consecutiveFailures))\n", stderr)
            }
        }
    }
    let sleepSec = consecutiveFailures >= 5 ? min(intervalSec * 3.0, 15.0) : intervalSec
    Thread.sleep(forTimeInterval: sleepSec)
}

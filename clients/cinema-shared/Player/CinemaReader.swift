import Foundation

/// mpv reads on its demux thread. Only the condition protects state shared with
/// URLSession and mpv's cancellation thread. No network wait on the main thread.
final class CinemaReader: NSObject, URLSessionDataDelegate, @unchecked Sendable {
    #if os(iOS)
    static let agent = "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) Hakoniwa-iOS mpv"
    #else
    static let agent = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) Hakoniwa-Mac mpv"
    #endif

    struct Config: Sendable {
        /// 首字节延迟对冲阈值：未收到响应头超过该时长即并发一个备胎请求。
        var firstByteHedgeDelay: TimeInterval = 1.2
        /// 慢速 HoL 对冲观测窗：已收到响应头但吞吐持续偏低超过该时长，发起备胎竞速。
        var slowHedgeDelay: TimeInterval = 2.8
        /// 慢速 HoL 吞吐下限（字节/秒），低于该速率判定当前连接被限速或路由劣质。
        var slowHedgeMinBytesPerSecond: Double = 180 * 1024
        /// 块剩余字节不足该值时不再另起备胎连接。
        var slowHedgeMinRemainingBytes: Int64 = 256 * 1024
        /// 无字节静默超时：连续该时长未收到响应头或任何新字节，主动断连切备胎或重试。
        var idleTimeout: TimeInterval = 8.0
        /// 单一定时器巡检周期（仅存在在途请求时启用，空闲即停）。
        var watchdogInterval: TimeInterval = 0.5
        /// 单主机最大并发连接数（当前块 + 预读/尾块 + 对冲备胎 + 余量，避开 115 高并发风控）。
        var maxConnectionsPerHost: Int = 4
        #if os(iOS)
        var headerSize: Int64 = 12 * 1024 * 1024
        var bodySize: Int64 = 8 * 1024 * 1024
        #else
        var headerSize: Int64 = 24 * 1024 * 1024
        var bodySize: Int64 = 16 * 1024 * 1024
        #endif

        static let `default` = Config()
    }

    private final class Block {
        let start: Int64
        var end: Int64 // exclusive
        var data = Data()
        var task: URLSessionDataTask?
        var taskOffset: Int64
        var taskStartedAt: TimeInterval?
        var taskResponseAt: TimeInterval?
        var taskLastActivityAt: TimeInterval?
        var taskBytesReceived: Int64 = 0

        var alternate: URLSessionDataTask?
        var alternateStart: Int64?
        var alternateOffset: Int64 = 0
        var alternateStartedAt: TimeInterval?
        var alternateResponseAt: TimeInterval?
        var alternateLastActivityAt: TimeInterval?
        var alternateBytesReceived: Int64 = 0
        var alternateResponseURL: URL?

        var retries = 0
        var persisted = false
        var prediction = false
        var ahead = false
        var firstByteHedged = false
        var slowHedged = false

        func cancel() {
            task?.cancel()
            task = nil
            cancelAlternate()
        }

        func cancelAlternate() {
            alternate?.cancel()
            clearAlternateState()
        }

        func clearAlternateState() {
            alternate = nil
            alternateStart = nil
            alternateOffset = 0
            alternateStartedAt = nil
            alternateResponseAt = nil
            alternateLastActivityAt = nil
            alternateBytesReceived = 0
            alternateResponseURL = nil
        }

        init(_ start: Int64, _ end: Int64) {
            self.start = start
            self.end = end
            self.taskOffset = start
        }

        var next: Int64 { start + Int64(data.count) }
    }

    private let gate = NSCondition()
    private let config: Config
    private let original: URL
    private let cache: CinemaDiskCache
    private let key: String?
    private var target: URL
    private var session: URLSession!
    private var watchdog: DispatchSourceTimer?
    private var blocks = [Block]()
    private var offset: Int64 = 0
    private var length: Int64?
    private var stopped = false
    private var seekGeneration: UInt64 = 0
    private var pendingSeek: UInt64?
    private var blocked = false
    private var interruptUntil: TimeInterval = 0
    private var rxSamples: [(at: TimeInterval, bytes: Int64)] = []
    private var rxLastAt: TimeInterval = 0

    /// 实时 HTTP 下载吞吐（近 2 秒滑动窗口，单位：字节/秒）。
    var currentDownloadBytesPerSecond: Double {
        gate.lock(); defer { gate.unlock() }
        let now = ProcessInfo.processInfo.systemUptime
        guard now - rxLastAt <= 2.5 else {
            rxSamples.removeAll(keepingCapacity: true)
            return 0
        }
        let cutoff = now - 2.0
        while let first = rxSamples.first, first.at < cutoff {
            rxSamples.removeFirst()
        }
        guard !rxSamples.isEmpty else { return 0 }
        let total = rxSamples.reduce(Int64(0)) { $0 + $1.bytes }
        let span = max(0.35, min(2.0, now - rxSamples[0].at))
        return Double(total) / span
    }

    private func recordRxBytesLocked(_ count: Int, at now: TimeInterval) {
        guard count > 0 else { return }
        rxLastAt = now
        rxSamples.append((now, Int64(count)))
        let cutoff = now - 2.2
        if rxSamples.count > 64 {
            rxSamples.removeAll { $0.at < cutoff }
        }
    }

    // libmpv posts SEEK before its demux thread can seek if that thread
    // is still blocked reading the previous position. Only interrupt that
    // read, never a read already started at the new position.
    func expectDistantSeek(_ distant: Bool = true) {
        gate.lock(); defer { gate.unlock() }
        pendingSeek = distant ? seekGeneration : nil
    }

    func seekStarted() {
        gate.lock(); defer { gate.unlock() }
        defer { pendingSeek = nil }
        guard pendingSeek == seekGeneration, blocked else { return }
        // The demuxer may immediately retry the old read. Stop interrupting
        // on the first seek callback, with a deadline for superseded seeks.
        interruptUntil = ProcessInfo.processInfo.systemUptime + 0.15
        gate.broadcast()
    }

    private var speculative = false
    private var failed = false
    private static let index: Int64 = 256 * 1024
    private static let watchdogQueue = DispatchQueue(label: "org.hakoniwa.cinema.reader-watchdog", qos: .utility)

    var didFail: Bool {
        gate.lock(); defer { gate.unlock() }
        return failed
    }

    private var indexStarted = false
    private var cues: CinemaSeekIndex?
    private var predictedTime: Double?

    // Parse once, off both the mpv and URLSession threads. Only complete,
    // immutable regions are passed to FFmpeg. A missing index is harmless.
    private func buildIndexIfReady() {
        guard !indexStarted, let predictedTime, predictedTime > 0, let length,
              let head = blocks.first(where: { $0.start == 0 && $0.next == $0.end }),
              head.data.starts(with: [0x1a, 0x45, 0xdf, 0xa3]),
              blocks.contains(where: { $0.next == length }) else { return }
        indexStarted = true
        let regions = blocks.filter { $0.next == $0.end }.map { ($0.start, $0.data) }
        DispatchQueue.global(qos: .userInitiated).async { [weak self] in
            guard let result = CinemaSeekIndex.parse(length: length, regions: regions), let self else { return }
            self.gate.lock(); defer { self.gate.unlock() }
            guard !self.stopped else { return }
            self.cues = result
            self.prefetchLocked()
        }
    }

    func predict(_ seconds: Double?) {
        gate.lock(); defer { gate.unlock() }
        predictedTime = seconds
        buildIndexIfReady()
        prefetchLocked()
    }

    private func prefetchLocked() {
        guard !stopped, let t = predictedTime, t > 0, let cues,
              let position = cues.offset(at: t), let length, position < length,
              position >= config.headerSize, !blocks.contains(where: { $0.start <= position && position < $0.end })
        else { return }
        // Include the preceding cluster if close: subtitle preroll and
        // interleaved audio can make mpv seek just before the video cue.
        let previous = cues.offset(at: t - 4) ?? position
        let start = previous <= position && position - previous <= config.bodySize / 2 ? previous : position
        for b in blocks where b.prediction { b.cancel() }
        blocks.removeAll { $0.prediction }
        let from = blocks.contains { $0.start <= start && start < $0.end } ? position : start
        let end = min(from + min(config.bodySize, length - from),
                      blocks.map(\.start).filter { $0 > from }.min() ?? length)
        guard end > position else { return }
        guard let key else { return }
        cache.ifMissing(key, position: position, total: length) { [weak self] in
            guard let self else { return }
            self.gate.lock(); defer { self.gate.unlock() }
            guard !self.stopped, self.predictedTime == t,
                  !self.blocks.contains(where: { $0.start < end && $0.end > from }) else { return }
            let hint = Block(from, end)
            hint.prediction = true
            self.blocks.append(hint)
            self.fetch(hint)
        }
    }

    private func abandonPrediction(_ b: Block) -> Bool {
        guard b.prediction || b.ahead else { return false }
        b.cancel()
        blocks.removeAll { $0 === b }
        updateWatchdogStateLocked()
        return true
    }

    func prepare(resume: Double = 0, background: Bool = true) {
        gate.lock(); defer { gate.unlock() }
        guard !stopped else { return }
        predictedTime = resume
        speculative = background
        _ = block(at: 0)
    }

    func claim(_ url: URL) -> Bool {
        gate.lock(); defer { gate.unlock() }
        guard !stopped, original == url else { return false }
        speculative = false
        evaluateWatchdogLocked(now: ProcessInfo.processInfo.systemUptime)
        return true
    }

    static func get(_ ptr: UnsafeMutableRawPointer) -> CinemaReader {
        Unmanaged<CinemaReader>.fromOpaque(ptr).takeUnretainedValue()
    }

    init(url: URL, cache: CinemaDiskCache = .shared, config: Config = .default, protocolClasses: [AnyClass]? = nil) {
        self.config = config
        self.cache = cache
        key = CinemaDiskCache.key(for: url)
        original = url
        target = url
        super.init()
        let sessionConfig = URLSessionConfiguration.ephemeral
        sessionConfig.urlCache = nil
        sessionConfig.httpCookieStorage = nil
        sessionConfig.urlCredentialStorage = nil
        sessionConfig.httpMaximumConnectionsPerHost = max(2, config.maxConnectionsPerHost)
        sessionConfig.timeoutIntervalForRequest = max(config.idleTimeout + 2, 8)
        if let protocolClasses {
            sessionConfig.protocolClasses = protocolClasses
        }
        session = URLSession(configuration: sessionConfig, delegate: self, delegateQueue: nil)
    }

    private func ensureWatchdogLocked() {
        guard !stopped, watchdog == nil else { return }
        let timer = DispatchSource.makeTimerSource(queue: Self.watchdogQueue)
        let intervalMs = max(20, Int((config.watchdogInterval * 1000).rounded()))
        timer.schedule(deadline: .now() + .milliseconds(intervalMs),
                       repeating: .milliseconds(intervalMs),
                       leeway: .milliseconds(min(50, intervalMs / 2)))
        timer.setEventHandler { [weak self] in
            guard let self else { return }
            self.gate.lock(); defer { self.gate.unlock() }
            guard !self.stopped else { return }
            self.evaluateWatchdogLocked(now: ProcessInfo.processInfo.systemUptime)
        }
        watchdog = timer
        timer.resume()
    }

    private func stopWatchdogLocked() {
        watchdog?.cancel()
        watchdog = nil
    }

    private func updateWatchdogStateLocked() {
        if stopped || !blocks.contains(where: { $0.task != nil || $0.alternate != nil }) {
            stopWatchdogLocked()
        } else {
            ensureWatchdogLocked()
        }
    }

    private func stopLocked() {
        for b in blocks {
            persist(b)
            b.cancel()
        }
        stopped = true
        stopWatchdogLocked()
        gate.broadcast()
        session.invalidateAndCancel()
    }

    func cancel() {
        gate.lock(); defer { gate.unlock() }
        if !stopped { stopLocked() }
    }

    private func persist(_ b: Block) {
        guard let key, let length, !b.persisted,
              b.next == b.end || b.data.count >= 64 * 1024 else { return }
        cache.store(b.data, key: key, start: b.start, total: length)
        b.persisted = true
    }

    private func load(_ b: Block) {
        guard let key else { fetch(b); return }
        cache.read(key, start: b.start, end: b.end, total: length) { [weak self, weak b] data, total in
            guard let self, let b else { return }
            self.gate.lock(); defer { self.gate.unlock() }
            guard !self.stopped, self.blocks.contains(where: { $0 === b }) else { return }
            guard let data, let total, self.length == nil || self.length == total else {
                self.fetch(b)
                return
            }
            self.length = total
            b.data = data
            b.end = b.next
            b.taskOffset = b.next
            b.persisted = true
            self.gate.broadcast()
            self.buildIndexIfReady()
            self.prepareNext(b)
        }
    }

    private func prepareNext(_ b: Block) {
        guard speculative, let length, b.end < length, b.start < config.headerSize else { return }
        let start = b.end < config.headerSize ? b.end : max(b.end, length - Self.index)
        _ = block(at: start, ahead: true)
    }

    private func makeRangeRequest(url: URL, from start: Int64, to endExclusive: Int64, background: Bool) -> URLRequest {
        var req = URLRequest(url: url)
        req.allowsExpensiveNetworkAccess = !background
        req.allowsConstrainedNetworkAccess = !background
        req.setValue(Self.agent, forHTTPHeaderField: "User-Agent")
        req.setValue("identity", forHTTPHeaderField: "Accept-Encoding")
        req.setValue("bytes=\(start)-\(endExclusive - 1)", forHTTPHeaderField: "Range")
        return req
    }

    private func fetch(_ b: Block) {
        let now = ProcessInfo.processInfo.systemUptime
        let startPos = b.next
        let req = makeRangeRequest(url: target, from: startPos, to: b.end, background: speculative || b.prediction)
        b.taskOffset = startPos
        b.taskStartedAt = now
        b.taskResponseAt = nil
        b.taskLastActivityAt = now
        b.taskBytesReceived = 0
        b.task = session.dataTask(with: req)
        if b.prediction { b.task?.priority = URLSessionTask.lowPriority }
        b.task?.resume()
        ensureWatchdogLocked()
    }

    private func startAlternate(_ b: Block, url: URL, from startPos: Int64, now: TimeInterval) {
        guard b.alternate == nil, startPos < b.end else { return }
        let req = makeRangeRequest(url: url, from: startPos, to: b.end, background: false)
        let alt = session.dataTask(with: req)
        alt.priority = URLSessionTask.highPriority
        b.alternate = alt
        b.alternateStart = startPos
        b.alternateOffset = startPos
        b.alternateStartedAt = now
        b.alternateResponseAt = nil
        b.alternateLastActivityAt = now
        b.alternateBytesReceived = 0
        b.alternateResponseURL = nil
        alt.resume()
        ensureWatchdogLocked()
    }

    private func promoteAlternate(_ b: Block) -> Bool {
        guard let alt = b.alternate else { return false }
        b.task = alt
        b.taskOffset = b.alternateOffset
        b.taskStartedAt = b.alternateStartedAt
        b.taskResponseAt = b.alternateResponseAt
        b.taskLastActivityAt = b.alternateLastActivityAt
        b.taskBytesReceived = b.alternateBytesReceived
        if let altURL = b.alternateResponseURL {
            target = altURL
        }
        b.clearAlternateState()
        return true
    }

    private func evaluateWatchdogLocked(now: TimeInterval) {
        guard !stopped else { return }
        let minRespObserve = min(1.0, config.slowHedgeDelay * 0.5)
        for b in blocks {
            // 1. 清理自身静默超时的备胎，避免僵尸连接占槽
            if let alt = b.alternate,
               let altLast = b.alternateLastActivityAt,
               now - altLast >= config.idleTimeout {
                alt.cancel()
                b.clearAlternateState()
            }

            guard let task = b.task else { continue }
            let isForeground = !speculative && !b.prediction && !b.ahead

            // 2. 独立无字节静默超时：连续 idleTimeout 无响应头或新字节，主动断连走备胎/断点续传
            if let last = b.taskLastActivityAt, now - last >= config.idleTimeout {
                if b.alternate != nil {
                    task.cancel()
                    _ = promoteAlternate(b)
                } else {
                    task.cancel()
                }
                continue
            }

            guard isForeground, b.retries == 0, b.alternate == nil, let startedAt = b.taskStartedAt else { continue }

            // 3. 首字节延迟对冲：未收到响应头超过 firstByteHedgeDelay
            if b.taskResponseAt == nil {
                if !b.firstByteHedged, now - startedAt >= config.firstByteHedgeDelay {
                    b.firstByteHedged = true
                    let hedgeURL = task.currentRequest?.url ?? target
                    startAlternate(b, url: hedgeURL, from: b.next, now: now)
                }
                continue
            }

            // 4. 慢速 HoL 对冲：已收到响应头但吞吐持续低于阈值，或半路突发静默超过 slowHedgeDelay，用 original 竞速新链路/边缘节点
            if !b.slowHedged,
               let respAt = b.taskResponseAt,
               b.end - b.next >= config.slowHedgeMinRemainingBytes,
               now - startedAt >= config.slowHedgeDelay,
               now - respAt >= minRespObserve {
                let avgBps = Double(b.taskBytesReceived) / max(0.001, now - respAt)
                let midStreamStalled = b.taskLastActivityAt.map { now - $0 >= config.slowHedgeDelay } ?? false
                if avgBps < config.slowHedgeMinBytesPerSecond || midStreamStalled {
                    b.slowHedged = true
                    startAlternate(b, url: original, from: b.next, now: now)
                }
            }
        }
        updateWatchdogStateLocked()
    }

    // Pin the header for MKV index round trips. Keep at most three body
    // windows (current, recent and read-ahead), even across random seeks.
    private func block(at pos: Int64, ahead: Bool = false) -> Block {
        if let i = blocks.firstIndex(where: { $0.start <= pos && pos < $0.end }) {
            let b = blocks.remove(at: i)
            if !ahead && (b.prediction || b.ahead) {
                b.ahead = false
                b.prediction = false
                b.task?.priority = URLSessionTask.highPriority
                evaluateWatchdogLocked(now: ProcessInfo.processInfo.systemUptime)
            }
            blocks.append(b)
            return b
        }
        if blocks.filter({ !$0.prediction }).count >= 4, let i = blocks.firstIndex(where: { $0.start != 0 && !$0.prediction }) {
            let evicted = blocks.remove(at: i)
            evicted.cancel()
            persist(evicted)
        }
        let limit = speculative && pos < config.headerSize ? min(length ?? config.headerSize, config.headerSize) : length ?? config.headerSize
        let end = pos + min(limit - pos, pos == 0 ? config.headerSize : config.bodySize)
        let b = Block(pos, min(end, blocks.map(\.start).filter { $0 > pos }.min() ?? end))
        b.ahead = ahead
        blocks.append(b)
        load(b)
        return b
    }

    func size() -> Int64 {
        gate.lock(); defer { gate.unlock() }
        if !stopped && length == nil { _ = block(at: 0) }
        while !stopped && length == nil { gate.wait() }
        return length ?? -1
    }

    func seek(_ pos: Int64) -> Int64 {
        gate.lock(); defer { gate.unlock() }
        guard !stopped, pos >= 0, pos <= (length ?? 0) else { return -1 }
        // Drop stale requests so a distant jump gets the next connection.
        blocks.removeAll { b in
            guard b.start != 0, b.end != length, b.next < b.end, !(b.start <= pos && pos < b.end) else { return false }
            b.cancel()
            persist(b)
            return true
        }
        if pos > 0 && pos < (length ?? 0) - Self.index { predictedTime = nil }
        interruptUntil = 0
        seekGeneration &+= 1
        offset = pos
        updateWatchdogStateLocked()
        return pos
    }

    func read(_ dst: UnsafeMutablePointer<CChar>, _ size: UInt64) -> Int64 {
        gate.lock(); defer { gate.unlock() }
        while !stopped {
            if let length, offset == length { return 0 }
            let b = block(at: offset)
            if offset >= b.next {
                if interruptUntil > ProcessInfo.processInfo.systemUptime { return -1 }
                blocked = true
                gate.wait()
                blocked = false
                continue
            }
            let n = min(Int(clamping: size), Int(b.next - offset))
            let i = Int(offset - b.start)
            b.data.copyBytes(to: UnsafeMutableRawPointer(dst).assumingMemoryBound(to: UInt8.self), from: i..<(i+n))
            offset += Int64(n)
            if let length, b.end < length, offset >= b.end - min(1024 * 1024, (b.end - b.start) / 2) {
                _ = block(at: b.end, ahead: true)
            }
            return Int64(n)
        }
        return -1
    }

    private func appendFreshBytesLocked(_ b: Block, data: Data, streamOffset: Int64) -> Bool {
        let overlap = max(Int64(0), b.next - streamOffset)
        guard overlap < Int64(data.count) else { return false }
        let fresh = overlap == 0 ? data : data.subdata(in: Int(overlap)..<data.count)
        let firstHeaderBytes = b.start == 0 && b.data.count < 4
        b.data.append(fresh)
        // Matroska files commonly place the seek index at the tail. Start
        // that small read while mpv is still parsing the head and fonts.
        if firstHeaderBytes, b.data.starts(with: [0x1a, 0x45, 0xdf, 0xa3]),
           let length, length > config.headerSize + Self.index {
            _ = block(at: length - Self.index, ahead: true)
        }
        return true
    }

    func urlSession(_ session: URLSession, dataTask: URLSessionDataTask, didReceive response: URLResponse,
                    completionHandler: @escaping (URLSession.ResponseDisposition) -> Void) {
        gate.lock(); defer { gate.unlock() }
        guard !stopped, let b = blocks.first(where: { $0.task === dataTask || $0.alternate === dataTask }) else {
            completionHandler(.cancel); return
        }
        let now = ProcessInfo.processInfo.systemUptime
        let isAlt = (b.alternate === dataTask)
        let expectedStart = isAlt ? (b.alternateStart ?? b.next) : b.taskOffset
        guard let h = response as? HTTPURLResponse, h.statusCode == 206, let url = h.url,
              url.scheme == original.scheme,
              let range = h.value(forHTTPHeaderField: "Content-Range"),
              let total = Int64(range.split(separator: "/").last ?? ""), total > expectedStart,
              length == nil || length == total,
              range == "bytes \(expectedStart)-\(min(b.end, total) - 1)/\(total)" else {
            completionHandler(.cancel)
            if isAlt {
                b.clearAlternateState()
                updateWatchdogStateLocked()
                return
            }
            b.task = nil
            // 115 302 后的 CDN 临时直链过期会返回 403/410：先回退到 original 重走 302 取新直链，不再直接判死流。
            if let http = response as? HTTPURLResponse,
               (http.statusCode == 403 || http.statusCode == 410),
               target != original,
               b.retries < 3 {
                target = original
                b.retries += 1
                b.clearAlternateState()
                fetch(b)
                updateWatchdogStateLocked()
                return
            }
            if promoteAlternate(b) || abandonPrediction(b) {
                updateWatchdogStateLocked()
                return
            }
            failed = true; stopLocked(); return
        }

        length = total
        b.end = min(b.end, total)

        if isAlt {
            b.alternateResponseAt = now
            b.alternateLastActivityAt = now
            b.alternateOffset = expectedStart
            b.alternateBytesReceived = 0
            b.alternateResponseURL = url
            // 首字节竞速：主连接尚未收到响应头，备胎先到直接接管
            if b.taskResponseAt == nil {
                b.task?.cancel()
                _ = promoteAlternate(b)
                gate.broadcast()
            }
        } else {
            let wasWaitingFirstByte = (b.taskResponseAt == nil)
            b.taskResponseAt = now
            b.taskLastActivityAt = now
            target = url
            // 首字节竞速主连接胜出，取消备胎；慢速对冲场景则保留备胎等数据追超裁决
            if wasWaitingFirstByte, b.alternate != nil, !b.slowHedged {
                b.cancelAlternate()
            }
            gate.broadcast()
        }
        completionHandler(.allow)
    }

    func urlSession(_ session: URLSession, dataTask: URLSessionDataTask, didReceive data: Data) {
        gate.lock(); defer { gate.unlock() }
        guard !stopped, let b = blocks.first(where: { $0.task === dataTask || $0.alternate === dataTask }) else { return }
        let now = ProcessInfo.processInfo.systemUptime
        recordRxBytesLocked(data.count, at: now)

        if b.alternate === dataTask {
            guard b.alternateOffset + Int64(data.count) <= b.end else {
                b.cancelAlternate()
                updateWatchdogStateLocked()
                return
            }
            let streamOffset = b.alternateOffset
            b.alternateOffset += Int64(data.count)
            b.alternateBytesReceived += Int64(data.count)
            if !data.isEmpty { b.alternateLastActivityAt = now }

            if appendFreshBytesLocked(b, data: data, streamOffset: streamOffset) {
                // 备胎已追平并超越慢主连接：立即无缝接管并终止慢连接
                b.task?.cancel()
                _ = promoteAlternate(b)
                gate.broadcast()
            }
            return
        }

        guard b.taskOffset + Int64(data.count) <= b.end else {
            if !abandonPrediction(b) { failed = true; stopLocked() }
            return
        }
        let streamOffset = b.taskOffset
        b.taskOffset += Int64(data.count)
        b.taskBytesReceived += Int64(data.count)
        if !data.isEmpty { b.taskLastActivityAt = now }

        if appendFreshBytesLocked(b, data: data, streamOffset: streamOffset) {
            if b.next == b.end {
                b.cancelAlternate()
            }
            gate.broadcast()
        }
    }

    func urlSession(_ session: URLSession, task: URLSessionTask, didCompleteWithError error: Error?) {
        gate.lock(); defer { gate.unlock() }
        guard !stopped, let b = blocks.first(where: { $0.task === task || $0.alternate === task }) else { return }
        if b.alternate === task {
            b.clearAlternateState()
            updateWatchdogStateLocked()
            return
        }
        b.task = nil
        if b.next == b.end {
            b.cancelAlternate()
            persist(b)
            buildIndexIfReady()
            prepareNext(b)
            updateWatchdogStateLocked()
            return
        }
        if promoteAlternate(b) {
            updateWatchdogStateLocked()
            return
        }
        if abandonPrediction(b) { return }
        // An empty disconnect may precede a partial one. Permit one more
        // range resume only after forward progress, never retry indefinitely.
        if !speculative && (b.retries == 0 || (b.retries == 1 && !b.data.isEmpty)) {
            b.retries += 1
            target = original
            fetch(b)
        } else {
            failed = true; stopLocked()
        }
    }
}

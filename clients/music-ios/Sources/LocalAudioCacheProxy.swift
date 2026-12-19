import Foundation
import Network

/// Tracks merged half-open byte intervals `[lower, upper)` written to a streaming `.part` file.
struct StreamByteRangeTracker: Equatable, Sendable {
    private(set) var ranges: [Range<Int64>] = []

    mutating func insert(_ range: Range<Int64>) {
        guard range.lowerBound < range.upperBound else { return }
        ranges.append(range)
        ranges.sort { $0.lowerBound < $1.lowerBound }
        var merged: [Range<Int64>] = []
        merged.reserveCapacity(ranges.count)
        for r in ranges {
            if let last = merged.last, r.lowerBound <= last.upperBound {
                merged[merged.count - 1] = last.lowerBound..<max(last.upperBound, r.upperBound)
            } else {
                merged.append(r)
            }
        }
        ranges = merged
    }

    func contains(_ range: Range<Int64>) -> Bool {
        guard range.lowerBound < range.upperBound else { return true }
        return ranges.contains { $0.lowerBound <= range.lowerBound && $0.upperBound >= range.upperBound }
    }

    func isComplete(totalLength: Int64) -> Bool {
        guard totalLength > 0 else { return false }
        return contains(0..<totalLength)
    }

    /// Returns the largest contiguous cached prefix starting at `offset` (up to `maxEnd`).
    func cachedSlice(from offset: Int64, maxEnd: Int64) -> Range<Int64>? {
        guard offset < maxEnd else { return nil }
        for r in ranges {
            if r.lowerBound <= offset && r.upperBound > offset {
                return offset..<min(r.upperBound, maxEnd)
            }
        }
        return nil
    }
}

/// Minimal HTTP/1.1 Range request parser for local loopback audio proxy connections.
struct LocalProxyHTTPRequest: Equatable, Sendable {
    let method: String
    let path: String
    let rangeStart: Int64?
    let rangeEnd: Int64?

    var hasRange: Bool { rangeStart != nil }

    static func parse(_ rawHeader: String) -> LocalProxyHTTPRequest? {
        let lines = rawHeader.components(separatedBy: "\r\n")
        guard let requestLine = lines.first else { return nil }
        let parts = requestLine.split(separator: " ", omittingEmptySubsequences: true)
        guard parts.count >= 2 else { return nil }
        let method = String(parts[0]).uppercased()
        let path = String(parts[1])

        var start: Int64?
        var end: Int64?
        for line in lines.dropFirst() {
            guard let colon = line.firstIndex(of: ":") else { continue }
            let name = line[..<colon].trimmingCharacters(in: .whitespaces).lowercased()
            guard name == "range" else { continue }
            let value = line[line.index(after: colon)...].trimmingCharacters(in: .whitespaces).lowercased()
            guard value.hasPrefix("bytes=") else { continue }
            let spec = value.dropFirst("bytes=".count).split(separator: ",").first.map(String.init) ?? ""
            let bounds = spec.split(separator: "-", maxSplits: 1, omittingEmptySubsequences: false)
            if bounds.count == 2 {
                start = Int64(bounds[0].trimmingCharacters(in: .whitespaces))
                let endStr = bounds[1].trimmingCharacters(in: .whitespaces)
                end = endStr.isEmpty ? nil : Int64(endStr)
            }
            break
        }
        return LocalProxyHTTPRequest(method: method, path: path, rangeStart: start, rangeEnd: end)
    }

    static func parseContentRange(_ header: String) -> (start: Int64, end: Int64, total: Int64?)? {
        // Format: "bytes 0-65535/1234567" or "bytes 0-65535/*"
        let trimmed = header.trimmingCharacters(in: .whitespaces)
        guard trimmed.lowercased().hasPrefix("bytes ") else { return nil }
        let body = trimmed.dropFirst("bytes ".count)
        let slashParts = body.split(separator: "/", maxSplits: 1)
        guard slashParts.count == 2 else { return nil }
        let dashParts = slashParts[0].split(separator: "-", maxSplits: 1)
        guard dashParts.count == 2,
              let start = Int64(dashParts[0].trimmingCharacters(in: .whitespaces)),
              let end = Int64(dashParts[1].trimmingCharacters(in: .whitespaces)) else { return nil }
        let totalStr = slashParts[1].trimmingCharacters(in: .whitespaces)
        let total = totalStr == "*" ? nil : Int64(totalStr)
        return (start, end, total)
    }
}

/// Watermark-based backpressure gate for `UpstreamRelay` so fast upstream networks cannot flood
/// `NWConnection` with unbounded buffered FLAC chunks and trigger iOS Jetsam kills.
struct ProxyBackpressureGate: Equatable, Sendable {
    let highWatermarkBytes: Int
    let lowWatermarkBytes: Int
    private(set) var inFlightBytes: Int = 0
    private(set) var isSuspended: Bool = false

    init(highWatermarkBytes: Int = 1_048_576, lowWatermarkBytes: Int = 262_144) {
        self.highWatermarkBytes = max(1, highWatermarkBytes)
        self.lowWatermarkBytes = max(0, min(lowWatermarkBytes, self.highWatermarkBytes))
    }

    /// Records bytes queued to `NWConnection.send`. Returns `true` when the upstream task should be suspended.
    mutating func enqueue(bytes: Int) -> Bool {
        guard bytes > 0 else { return false }
        inFlightBytes += bytes
        if !isSuspended && inFlightBytes >= highWatermarkBytes {
            isSuspended = true
            return true
        }
        return false
    }

    /// Records bytes flushed by `NWConnection.send`'s completion callback. Returns `true` when the upstream task should resume.
    mutating func complete(bytes: Int) -> Bool {
        guard bytes > 0 else { return false }
        inFlightBytes = max(0, inFlightBytes - bytes)
        if isSuspended && inFlightBytes <= lowWatermarkBytes {
            isSuspended = false
            return true
        }
        return false
    }

    mutating func reset() {
        inFlightBytes = 0
        isSuspended = false
    }
}

/// Transparent local loopback (`127.0.0.1`) HTTP Range proxy that streams audio bytes directly to AVPlayer
/// while simultaneously writing them to a `.part` cache file, eliminating duplicate 2x downloads.
///
/// Key architecture invariants:
/// - Reuses a single shared `URLSession` across all upstream Range requests (TCP/TLS/HTTP2 multiplexing).
/// - Applies high/low watermark backpressure (`task.suspend()` / `task.resume()`) to cap in-flight memory.
/// - Keeps a persistent write `FileHandle` per `StreamEntry` instead of open/seek/write/close per chunk.
/// - Copies completed `.part` files asynchronously on a low-priority utility queue with atomic rename.
/// - Detects & recovers from iOS background `NWListener` teardown and supports seamless URL port rebinding.
/// - Uses `StreamByteRangeTracker.cachedSlice(from:maxEnd:)` to serve partial prefix hits locally and fetch
///   only the missing tail from upstream.
final class LocalAudioCacheProxy: @unchecked Sendable {
    static let shared = LocalAudioCacheProxy()

    final class StreamEntry: @unchecked Sendable {
        private static let commitQueue = DispatchQueue(
            label: "org.hakoniwa.yinqi.local-audio-proxy.commit",
            qos: .utility
        )

        let token: String
        let song: Song
        let upstream: StreamTarget
        let partURL: URL
        let onCommit: (@Sendable (URL, Song, StreamVariant, String?) -> Void)?

        private let lock = NSLock()
        private(set) var tracker = StreamByteRangeTracker()
        private(set) var totalLength: Int64?
        private(set) var contentType: String
        private(set) var committed = false
        private(set) var lastTouched = Date()
        private var writeHandle: FileHandle?
        private var invalidated = false
        private var isCommitting = false
        private var deletePartAfterCommit = false
        private var _writeHandleOpenCount = 0

        init(
            token: String,
            song: Song,
            upstream: StreamTarget,
            partURL: URL,
            onCommit: (@Sendable (URL, Song, StreamVariant, String?) -> Void)?
        ) {
            self.token = token
            self.song = song
            self.upstream = upstream
            self.partURL = partURL
            self.onCommit = onCommit
            let fallbackMime = Self.defaultMime(for: song, target: upstream)
            if let upstreamMime = upstream.mimeType, !Self.isGenericMime(upstreamMime) {
                self.contentType = upstreamMime.split(separator: ";").first
                    .map { String($0).trimmingCharacters(in: .whitespacesAndNewlines).lowercased() } ?? fallbackMime
            } else {
                self.contentType = fallbackMime
            }
        }

        static func isGenericMime(_ mime: String?) -> Bool {
            guard let normalized = mime?.split(separator: ";").first
                .map({ String($0).trimmingCharacters(in: .whitespacesAndNewlines).lowercased() }),
                  !normalized.isEmpty else {
                return true
            }
            return normalized == "application/octet-stream"
                || normalized == "binary/octet-stream"
                || normalized == "application/binary"
        }

        deinit {
            closeWriteHandleLocked()
        }

        var writeHandleOpenCount: Int {
            lock.lock()
            defer { lock.unlock() }
            return _writeHandleOpenCount
        }

        private static func defaultMime(for song: Song, target: StreamTarget) -> String {
            if target.isMP4Indexed || target.variant == .apple || target.variant == .saver {
                return "audio/mp4"
            }
            switch song.format {
            case "flac": return "audio/flac"
            case "mp3": return "audio/mpeg"
            case "m4a", "aac", "alac": return "audio/mp4"
            case "wav": return "audio/wav"
            default: return "application/octet-stream"
            }
        }

        func touch() {
            lock.lock()
            lastTouched = Date()
            lock.unlock()
        }

        func metadata() -> (totalLength: Int64?, contentType: String) {
            lock.lock()
            defer { lock.unlock() }
            return (totalLength, contentType)
        }

        func updateMetadata(totalLength: Int64?, contentType: String?) {
            lock.lock()
            if let totalLength, totalLength > 0 {
                self.totalLength = totalLength
            }
            if let contentType, !contentType.isEmpty {
                let normalized = contentType.split(separator: ";").first
                    .map { String($0).trimmingCharacters(in: .whitespacesAndNewlines).lowercased() } ?? contentType
                if !Self.isGenericMime(normalized) || Self.isGenericMime(self.contentType) {
                    self.contentType = normalized
                }
            }
            lastTouched = Date()
            lock.unlock()
        }

        func canServeLocally(start: Int64, end: Int64) -> Bool {
            lock.lock()
            defer { lock.unlock() }
            return tracker.contains(start..<(end + 1))
        }

        func cachedSlice(from offset: Int64, maxEnd: Int64) -> Range<Int64>? {
            lock.lock()
            defer { lock.unlock() }
            return tracker.cachedSlice(from: offset, maxEnd: maxEnd)
        }

        func invalidate() {
            lock.lock()
            invalidated = true
            closeWriteHandleLocked()
            lock.unlock()
        }

        /// Marks the entry as evicted. Returns `true` if the caller may delete `partURL` immediately,
        /// or `false` if an async commit copy is in flight (the commit worker will remove `partURL` once finished).
        func invalidateForEviction() -> Bool {
            lock.lock()
            defer { lock.unlock() }
            invalidated = true
            closeWriteHandleLocked()
            if isCommitting {
                deletePartAfterCommit = true
                return false
            }
            return true
        }

        private func closeWriteHandleLocked() {
            if let handle = writeHandle {
                try? handle.close()
                writeHandle = nil
            }
        }

        func writeChunk(_ data: Data, at offset: Int64) {
            guard !data.isEmpty else { return }
            var commitPlan: (sourceURL: URL, stagingURL: URL, finalURL: URL, mime: String)?

            lock.lock()
            guard !invalidated else {
                lock.unlock()
                return
            }
            lastTouched = Date()
            do {
                let handle: FileHandle
                if let existing = writeHandle {
                    handle = existing
                } else {
                    if !FileManager.default.fileExists(atPath: partURL.path) {
                        FileManager.default.createFile(atPath: partURL.path, contents: nil)
                    }
                    let opened = try FileHandle(forWritingTo: partURL)
                    writeHandle = opened
                    _writeHandleOpenCount += 1
                    handle = opened
                }
                try handle.seek(toOffset: UInt64(max(0, offset)))
                try handle.write(contentsOf: data)
                tracker.insert(offset..<(offset + Int64(data.count)))
                if !committed, let total = totalLength, total > 0, tracker.isComplete(totalLength: total) {
                    committed = true
                    isCommitting = true
                    try? handle.synchronize()
                    closeWriteHandleLocked()
                    let dir = partURL.deletingLastPathComponent()
                    let unique = UUID().uuidString.lowercased()
                    let stagingURL = dir.appending(component: "\(token)-\(unique).staging.tmp")
                    let finalURL = dir.appending(component: "\(token)-\(unique).commit.tmp")
                    commitPlan = (partURL, stagingURL, finalURL, contentType)
                }
            } catch {
                // Close potentially broken descriptor so the next chunk can reopen cleanly.
                closeWriteHandleLocked()
            }
            lock.unlock()

            // Perform multi-megabyte file copy asynchronously on a low-priority background queue
            // with staging + atomic rename so URLSession callbacks and concurrent readers never stall.
            if let plan = commitPlan {
                let entrySong = song
                let entryVariant = upstream.variant
                let commitHandler = onCommit
                Self.commitQueue.async { [weak self] in
                    let fm = FileManager.default
                    defer {
                        var shouldDeletePart = false
                        if let self {
                            self.lock.lock()
                            self.isCommitting = false
                            shouldDeletePart = self.deletePartAfterCommit
                            self.deletePartAfterCommit = false
                            self.lock.unlock()
                        }
                        if shouldDeletePart {
                            try? fm.removeItem(at: plan.sourceURL)
                        }
                    }
                    do {
                        try? fm.removeItem(at: plan.stagingURL)
                        try? fm.removeItem(at: plan.finalURL)
                        try fm.copyItem(at: plan.sourceURL, to: plan.stagingURL)
                        try fm.moveItem(at: plan.stagingURL, to: plan.finalURL)
                        commitHandler?(plan.finalURL, entrySong, entryVariant, plan.mime)
                    } catch {
                        try? fm.removeItem(at: plan.stagingURL)
                        try? fm.removeItem(at: plan.finalURL)
                        // Non-fatal: playback continues cleanly even if commit copy fails.
                    }
                }
            }
        }

        func readLocal(start: Int64, length: Int) -> Data? {
            guard length > 0 else { return Data() }
            lock.lock()
            let isInvalid = invalidated
            let url = partURL
            lock.unlock()
            guard !isInvalid else { return nil }
            guard let handle = try? FileHandle(forReadingFrom: url) else { return nil }
            defer { try? handle.close() }
            do {
                try handle.seek(toOffset: UInt64(max(0, start)))
                return try handle.read(upToCount: length)
            } catch {
                return nil
            }
        }
    }

    private enum ListenerState {
        case stopped
        case starting
        case ready
        case failed
    }

    private let queue = DispatchQueue(label: "org.hakoniwa.yinqi.local-audio-proxy", qos: .userInitiated)
    private let lock = NSLock()
    private var listener: NWListener?
    private var listenerState: ListenerState = .stopped
    private var port: UInt16 = 0
    private var entriesByToken: [String: StreamEntry] = [:]
    private var tokenByCacheKey: [String: String] = [:]
    private let partsDirectory: URL
    private let maxRetainedEntries = 8

    private let sessionDispatcher: ProxySessionDispatcher
    internal let sharedUpstreamSession: URLSession
    internal let upstreamSessionCreateCount: Int

    init(partsDirectory: URL? = nil) {
        let dir = partsDirectory ?? FileManager.default.urls(for: .cachesDirectory, in: .userDomainMask)[0]
            .appending(components: "Yinqi", "StreamParts")
        self.partsDirectory = dir
        try? FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)

        let dispatcher = ProxySessionDispatcher()
        let config = URLSessionConfiguration.ephemeral
        config.httpCookieStorage = nil
        config.httpShouldSetCookies = false
        config.urlCache = nil
        config.requestCachePolicy = .reloadIgnoringLocalCacheData
        config.timeoutIntervalForRequest = 30
        config.timeoutIntervalForResource = 300
        config.httpMaximumConnectionsPerHost = 6
        self.sessionDispatcher = dispatcher
        self.sharedUpstreamSession = URLSession(configuration: config, delegate: dispatcher, delegateQueue: nil)
        self.upstreamSessionCreateCount = 1

        cleanupStaleParts()
    }

    deinit {
        listener?.cancel()
        sessionDispatcher.cancelAll()
        sharedUpstreamSession.invalidateAndCancel()
        for entry in entriesByToken.values {
            entry.invalidate()
        }
    }

    func startIfNeeded() {
        lock.lock()
        if listener != nil, (listenerState == .starting || listenerState == .ready) {
            lock.unlock()
            return
        }
        let staleListener = listener
        listener = nil
        port = 0
        listenerState = .stopped

        let params = NWParameters.tcp
        params.requiredLocalEndpoint = .hostPort(host: .ipv4(.loopback), port: .any)
        guard let newListener = try? NWListener(using: params) else {
            lock.unlock()
            staleListener?.cancel()
            return
        }
        listener = newListener
        listenerState = .starting
        lock.unlock()
        staleListener?.cancel()

        newListener.stateUpdateHandler = { [weak self] state in
            guard let self else { return }
            switch state {
            case .ready:
                if let boundPort = newListener.port?.rawValue {
                    self.lock.lock()
                    if self.listener === newListener {
                        self.port = boundPort
                        self.listenerState = .ready
                    }
                    self.lock.unlock()
                }
            case .failed, .cancelled:
                self.lock.lock()
                if self.listener === newListener {
                    self.listener = nil
                    self.port = 0
                    self.listenerState = .failed
                }
                self.lock.unlock()
            default:
                break
            }
        }

        newListener.newConnectionHandler = { [weak self] connection in
            self?.handleConnection(connection)
        }
        newListener.start(queue: queue)
    }

    func stop() {
        lock.lock()
        let active = listener
        listener = nil
        listenerState = .stopped
        port = 0
        lock.unlock()
        active?.cancel()
        sessionDispatcher.cancelAll()
    }

    var listeningPort: UInt16 {
        lock.lock()
        defer { lock.unlock() }
        return port
    }

    var isAlive: Bool {
        lock.lock()
        defer { lock.unlock() }
        return listener != nil && listenerState == .ready && port > 0
    }

    /// Checks whether the loopback listener is still bound & healthy (iOS may reclaim it in background).
    /// Restarts the listener immediately if it died and returns `false` when a restart was needed.
    @discardableResult
    func ensureAlive() -> Bool {
        if isAlive { return true }
        startIfNeeded()
        return false
    }

    /// Ensures the loopback listener is running and bound to a live port, waiting briefly if restarting.
    @discardableResult
    func ensureStarted(timeoutSeconds: Double = 1.0) async -> UInt16 {
        if isAlive {
            return listeningPort
        }
        startIfNeeded()
        let deadline = ContinuousClock.now + .milliseconds(Int(max(50, timeoutSeconds * 1000)))
        while ContinuousClock.now < deadline {
            if isAlive {
                return listeningPort
            }
            try? await Task.sleep(for: .milliseconds(20))
        }
        return listeningPort
    }

    func isLocalProxyURL(_ url: URL) -> Bool {
        url.scheme?.lowercased() == "http"
            && url.host == "127.0.0.1"
            && url.path.hasPrefix("/s/")
    }

    /// Returns `true` if `url` points at our local proxy on a dead or superseded listener port.
    func needsRebind(url: URL) -> Bool {
        guard isLocalProxyURL(url) else { return false }
        lock.lock()
        let alive = (listener != nil && listenerState == .ready && port > 0)
        let currentPort = port
        lock.unlock()
        guard alive else { return true }
        return url.port != Int(currentPort)
    }

    /// Rebinds an existing local proxy URL to the current active listener port while keeping its cached `.part` entry.
    func rebindURLIfNeeded(_ url: URL) -> URL? {
        guard isLocalProxyURL(url) else { return nil }
        let currentPort = listeningPort
        guard currentPort > 0 else { return nil }
        guard lookupEntry(path: url.path) != nil else { return nil }
        return URL(string: "http://127.0.0.1:\(currentPort)\(url.path)")
    }

    /// Test hook simulating iOS background socket reclamation (`NWListener` killed by OS).
    internal func simulateListenerDropForTesting() {
        lock.lock()
        let active = listener
        listener = nil
        listenerState = .failed
        port = 0
        lock.unlock()
        active?.cancel()
    }

    /// Returns a proxied `StreamTarget` pointing to `127.0.0.1` so AVPlayer plays & caches in one pass.
    /// Falls back to `nil` if the local proxy isn't bound yet or the target is already local.
    func proxyTarget(
        for song: Song,
        upstream: StreamTarget,
        onCommit: (@Sendable (URL, Song, StreamVariant, String?) -> Void)?
    ) -> StreamTarget? {
        guard upstream.source != .local else { return nil }
        startIfNeeded()
        lock.lock()
        let currentPort = port
        guard currentPort > 0 else {
            lock.unlock()
            return nil
        }
        let cacheKey = "\(song.id)|\(upstream.variant.rawValue)|\(upstream.url.absoluteString)"
        let entry: StreamEntry
        if let existingToken = tokenByCacheKey[cacheKey], let existing = entriesByToken[existingToken] {
            existing.touch()
            entry = existing
        } else {
            let token = UUID().uuidString.lowercased()
            let ext = Self.pathExtension(for: song, target: upstream)
            let partURL = partsDirectory.appending(component: "\(token).\(ext).part")
            let created = StreamEntry(token: token, song: song, upstream: upstream, partURL: partURL, onCommit: onCommit)
            entriesByToken[token] = created
            tokenByCacheKey[cacheKey] = token
            entry = created
            pruneEntriesLocked()
        }
        lock.unlock()

        let ext = Self.pathExtension(for: song, target: upstream)
        guard let proxyURL = URL(string: "http://127.0.0.1:\(currentPort)/s/\(entry.token).\(ext)") else {
            return nil
        }
        return StreamTarget(
            url: proxyURL,
            source: upstream.source,
            variant: upstream.variant,
            profile: upstream.profile,
            resolutionMS: upstream.resolutionMS,
            cookie: nil,
            isMP4Indexed: upstream.isMP4Indexed,
            mimeType: upstream.mimeType
        )
    }

    /// True if the song currently has an active/recent streaming proxy session that will auto-commit on completion.
    func isStreamingThroughProxy(songID: String) -> Bool {
        lock.lock()
        defer { lock.unlock() }
        return entriesByToken.values.contains { $0.song.id == songID }
    }

    /// Internal lookup helper for unit tests to inspect entry state (e.g. handle open count / tracker).
    internal func streamEntry(forSongID songID: String) -> StreamEntry? {
        lock.lock()
        defer { lock.unlock() }
        return entriesByToken.values.first { $0.song.id == songID }
    }

    private static func pathExtension(for song: Song, target: StreamTarget) -> String {
        if target.isMP4Indexed || target.variant == .apple || target.variant == .saver {
            return "m4a"
        }
        let fmt = song.format
        if ["flac", "mp3", "m4a", "wav", "aac", "alac", "aiff", "aif"].contains(fmt) {
            return fmt
        }
        if let mime = target.mimeType?.split(separator: ";").first
            .map({ String($0).trimmingCharacters(in: .whitespacesAndNewlines).lowercased() }) {
            switch mime {
            case "audio/flac", "audio/x-flac": return "flac"
            case "audio/mpeg", "audio/mp3": return "mp3"
            case "audio/wav", "audio/x-wav": return "wav"
            case "audio/mp4", "audio/x-m4a", "audio/aac", "audio/aacp", "audio/alac": return "m4a"
            case "audio/aiff", "audio/x-aiff": return "aiff"
            case "audio/ogg", "audio/opus": return "ogg"
            default: break
            }
        }
        return "m4a"
    }

    private func pruneEntriesLocked() {
        guard entriesByToken.count > maxRetainedEntries else { return }
        let sorted = entriesByToken.values.sorted { $0.lastTouched < $1.lastTouched }
        let dropCount = entriesByToken.count - maxRetainedEntries
        for entry in sorted.prefix(dropCount) {
            entriesByToken.removeValue(forKey: entry.token)
            tokenByCacheKey = tokenByCacheKey.filter { $0.value != entry.token }
            if entry.invalidateForEviction() {
                try? FileManager.default.removeItem(at: entry.partURL)
            }
        }
    }

    private func cleanupStaleParts() {
        guard let items = try? FileManager.default.contentsOfDirectory(at: partsDirectory, includingPropertiesForKeys: nil) else {
            return
        }
        for url in items {
            try? FileManager.default.removeItem(at: url)
        }
    }

    private func lookupEntry(path: String) -> StreamEntry? {
        // Expected path: /s/<token>.<ext>
        guard path.hasPrefix("/s/") else { return nil }
        let filename = String(path.dropFirst(3))
        let token = filename.split(separator: ".").first.map(String.init) ?? filename
        lock.lock()
        let entry = entriesByToken[token]
        lock.unlock()
        entry?.touch()
        return entry
    }

    // MARK: - Connection Handling

    private func handleConnection(_ connection: NWConnection) {
        connection.start(queue: queue)
        readRequestHeader(connection: connection, buffer: Data())
    }

    private func readRequestHeader(connection: NWConnection, buffer: Data) {
        connection.receive(minimumIncompleteLength: 1, maximumLength: 16_384) { [weak self] data, _, isComplete, error in
            guard let self else { connection.cancel(); return }
            if error != nil {
                connection.cancel()
                return
            }
            var next = buffer
            if let data { next.append(data) }
            let delimiter = Data("\r\n\r\n".utf8)
            if let range = next.range(of: delimiter) {
                let headerData = next[..<range.lowerBound]
                guard let headerString = String(data: headerData, encoding: .utf8),
                      let req = LocalProxyHTTPRequest.parse(headerString) else {
                    self.sendError(connection: connection, status: "400 Bad Request")
                    return
                }
                self.dispatchRequest(req, on: connection)
                return
            }
            if isComplete || next.count > 65_536 {
                connection.cancel()
                return
            }
            self.readRequestHeader(connection: connection, buffer: next)
        }
    }

    private func dispatchRequest(_ req: LocalProxyHTTPRequest, on connection: NWConnection) {
        guard let entry = lookupEntry(path: req.path) else {
            sendError(connection: connection, status: "404 Not Found")
            return
        }
        guard req.method == "GET" || req.method == "HEAD" else {
            sendError(connection: connection, status: "405 Method Not Allowed")
            return
        }

        let meta = entry.metadata()
        if let total = meta.totalLength, total > 0 {
            let start = max(0, req.rangeStart ?? 0)
            let end = min(total - 1, req.rangeEnd ?? (total - 1))
            if start <= end {
                if req.method == "HEAD" {
                    serveHeadersOnly(req: req, start: start, end: end, total: total, contentType: meta.contentType, on: connection)
                    return
                }
                if let slice = entry.cachedSlice(from: start, maxEnd: end + 1) {
                    if slice.lowerBound == start && slice.upperBound == end + 1 {
                        // Full local hit: serve entirely from disk without hitting upstream.
                        serveFromDisk(entry: entry, req: req, start: start, end: end, total: total, contentType: meta.contentType, on: connection)
                        return
                    }
                    if slice.lowerBound == start && slice.upperBound > start && slice.upperBound <= end {
                        // Partial local hit: stream cached prefix from disk, then fetch ONLY the missing tail from upstream.
                        servePartialHitFromDiskThenUpstream(
                            entry: entry,
                            req: req,
                            start: start,
                            cachedEndExclusive: slice.upperBound,
                            end: end,
                            total: total,
                            contentType: meta.contentType,
                            on: connection
                        )
                        return
                    }
                }
            }
        }
        streamFromUpstream(entry: entry, req: req, on: connection, tailMode: nil)
    }

    private func makeResponseHeaderBytes(
        hasRange: Bool,
        start: Int64,
        end: Int64,
        total: Int64,
        contentType: String
    ) -> Data {
        let contentLength = end - start + 1
        var lines = [
            hasRange ? "HTTP/1.1 206 Partial Content" : "HTTP/1.1 200 OK",
            "Content-Type: \(contentType)",
            "Accept-Ranges: bytes",
            "Content-Length: \(contentLength)",
            "Connection: close"
        ]
        if hasRange {
            lines.append("Content-Range: bytes \(start)-\(end)/\(total)")
        }
        return Data((lines.joined(separator: "\r\n") + "\r\n\r\n").utf8)
    }

    private func serveHeadersOnly(
        req: LocalProxyHTTPRequest,
        start: Int64,
        end: Int64,
        total: Int64,
        contentType: String,
        on connection: NWConnection
    ) {
        let headerBytes = makeResponseHeaderBytes(hasRange: req.hasRange, start: start, end: end, total: total, contentType: contentType)
        connection.send(content: headerBytes, isComplete: true, completion: .contentProcessed { _ in
            connection.cancel()
        })
    }

    private func serveFromDisk(
        entry: StreamEntry,
        req: LocalProxyHTTPRequest,
        start: Int64,
        end: Int64,
        total: Int64,
        contentType: String,
        on connection: NWConnection
    ) {
        let contentLength = end - start + 1
        let headerBytes = makeResponseHeaderBytes(hasRange: req.hasRange, start: start, end: end, total: total, contentType: contentType)
        connection.send(content: headerBytes, completion: .contentProcessed { [weak self] err in
            guard let self, err == nil else { connection.cancel(); return }
            self.sendDiskChunk(entry: entry, offset: start, remaining: contentLength, on: connection) {
                connection.send(content: nil, isComplete: true, completion: .contentProcessed { _ in connection.cancel() })
            }
        })
    }

    private func servePartialHitFromDiskThenUpstream(
        entry: StreamEntry,
        req: LocalProxyHTTPRequest,
        start: Int64,
        cachedEndExclusive: Int64,
        end: Int64,
        total: Int64,
        contentType: String,
        on connection: NWConnection
    ) {
        let localBytesCount = cachedEndExclusive - start
        let headerBytes = makeResponseHeaderBytes(hasRange: req.hasRange, start: start, end: end, total: total, contentType: contentType)
        connection.send(content: headerBytes, completion: .contentProcessed { [weak self] err in
            guard let self, err == nil else { connection.cancel(); return }
            self.sendDiskChunk(entry: entry, offset: start, remaining: localBytesCount, on: connection) { [weak self] in
                guard let self else { connection.cancel(); return }
                let tailReq = LocalProxyHTTPRequest(
                    method: "GET",
                    path: req.path,
                    rangeStart: cachedEndExclusive,
                    rangeEnd: end
                )
                let tailMode = TailRelayMode(expectedStart: cachedEndExclusive, expectedEnd: end)
                self.streamFromUpstream(entry: entry, req: tailReq, on: connection, tailMode: tailMode)
            }
        })
    }

    private func sendDiskChunk(
        entry: StreamEntry,
        offset: Int64,
        remaining: Int64,
        on connection: NWConnection,
        onFinished: @escaping @Sendable () -> Void
    ) {
        guard remaining > 0 else {
            onFinished()
            return
        }
        let chunkSize = Int(min(remaining, 131_072))
        guard let data = entry.readLocal(start: offset, length: chunkSize), !data.isEmpty else {
            connection.cancel()
            return
        }
        let nextOffset = offset + Int64(data.count)
        let nextRemaining = remaining - Int64(data.count)
        connection.send(content: data, completion: .contentProcessed { [weak self] err in
            guard let self, err == nil else { connection.cancel(); return }
            self.sendDiskChunk(entry: entry, offset: nextOffset, remaining: nextRemaining, on: connection, onFinished: onFinished)
        })
    }

    private func streamFromUpstream(
        entry: StreamEntry,
        req: LocalProxyHTTPRequest,
        on connection: NWConnection,
        tailMode: TailRelayMode?
    ) {
        var urlRequest = URLRequest(url: entry.upstream.url)
        urlRequest.httpMethod = req.method
        urlRequest.setValue(MusicHTTP.userAgent, forHTTPHeaderField: "User-Agent")
        if entry.upstream.source == .hakoniwa, let cookie = entry.upstream.cookie {
            urlRequest.setValue("\(cookie.name)=\(cookie.value)", forHTTPHeaderField: "Cookie")
        }
        if let start = req.rangeStart {
            if let end = req.rangeEnd {
                urlRequest.setValue("bytes=\(start)-\(end)", forHTTPHeaderField: "Range")
            } else {
                urlRequest.setValue("bytes=\(start)-", forHTTPHeaderField: "Range")
            }
        }

        let task = sharedUpstreamSession.dataTask(with: urlRequest)
        let relay = UpstreamRelay(
            entry: entry,
            request: req,
            connection: connection,
            task: task,
            tailMode: tailMode,
            onRemove: { [weak sessionDispatcher] taskID in
                sessionDispatcher?.unregister(taskID: taskID)
            }
        )
        sessionDispatcher.register(relay, for: task.taskIdentifier)
        connection.stateUpdateHandler = { [weak relay] state in
            if case .cancelled = state { relay?.cancel() }
            if case .failed = state { relay?.cancel() }
        }
        task.resume()
    }

    private func sendError(connection: NWConnection, status: String) {
        let raw = "HTTP/1.1 \(status)\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"
        connection.send(content: Data(raw.utf8), isComplete: true, completion: .contentProcessed { _ in
            connection.cancel()
        })
    }
}

private struct TailRelayMode: Sendable {
    let expectedStart: Int64
    let expectedEnd: Int64

    var expectedLength: Int64 { expectedEnd - expectedStart + 1 }
}

private final class ProxySessionDispatcher: NSObject, URLSessionDataDelegate, @unchecked Sendable {
    private let lock = NSLock()
    private var relaysByTaskID: [Int: UpstreamRelay] = [:]

    func register(_ relay: UpstreamRelay, for taskID: Int) {
        lock.lock()
        relaysByTaskID[taskID] = relay
        lock.unlock()
    }

    @discardableResult
    func unregister(taskID: Int) -> UpstreamRelay? {
        lock.lock()
        let removed = relaysByTaskID.removeValue(forKey: taskID)
        lock.unlock()
        return removed
    }

    func cancelAll() {
        lock.lock()
        let all = Array(relaysByTaskID.values)
        relaysByTaskID.removeAll()
        lock.unlock()
        for relay in all {
            relay.cancel()
        }
    }

    private func relay(for taskID: Int) -> UpstreamRelay? {
        lock.lock()
        defer { lock.unlock() }
        return relaysByTaskID[taskID]
    }

    func urlSession(
        _ session: URLSession,
        dataTask: URLSessionDataTask,
        didReceive response: URLResponse,
        completionHandler: @escaping (URLSession.ResponseDisposition) -> Void
    ) {
        guard let relay = relay(for: dataTask.taskIdentifier) else {
            completionHandler(.cancel)
            return
        }
        relay.handleResponse(response, completionHandler: completionHandler)
    }

    func urlSession(_ session: URLSession, dataTask: URLSessionDataTask, didReceive data: Data) {
        relay(for: dataTask.taskIdentifier)?.handleData(data)
    }

    func urlSession(_ session: URLSession, task: URLSessionTask, didCompleteWithError error: Error?) {
        let relay = unregister(taskID: task.taskIdentifier)
        relay?.handleComplete(error: error)
    }
}

private final class UpstreamRelay: @unchecked Sendable {
    private let entry: LocalAudioCacheProxy.StreamEntry
    private let request: LocalProxyHTTPRequest
    private let connection: NWConnection
    private let tailMode: TailRelayMode?
    private let onRemove: (Int) -> Void

    private let lock = NSLock()
    private var task: URLSessionDataTask?
    private let taskID: Int
    private var writeOffset: Int64 = 0
    private var tailBytesForwarded: Int64 = 0
    private var shouldCacheBody = false
    private var cancelled = false
    private var backpressure = ProxyBackpressureGate()

    init(
        entry: LocalAudioCacheProxy.StreamEntry,
        request: LocalProxyHTTPRequest,
        connection: NWConnection,
        task: URLSessionDataTask,
        tailMode: TailRelayMode?,
        onRemove: @escaping (Int) -> Void
    ) {
        self.entry = entry
        self.request = request
        self.connection = connection
        self.task = task
        self.taskID = task.taskIdentifier
        self.tailMode = tailMode
        self.onRemove = onRemove
    }

    func cancel() {
        lock.lock()
        guard !cancelled else { lock.unlock(); return }
        cancelled = true
        backpressure.reset()
        let activeTask = task
        task = nil
        lock.unlock()
        onRemove(taskID)
        activeTask?.cancel()
    }

    func handleResponse(
        _ response: URLResponse,
        completionHandler: @escaping (URLSession.ResponseDisposition) -> Void
    ) {
        guard let http = response as? HTTPURLResponse else {
            completionHandler(.cancel)
            finish(error: true)
            return
        }
        let status = http.statusCode
        let upstreamMime = http.value(forHTTPHeaderField: "Content-Type")?
            .split(separator: ";").first.map { String($0).trimmingCharacters(in: .whitespacesAndNewlines).lowercased() }
        let knownMime = entry.metadata().contentType
        let mime: String
        if let upstreamMime, !upstreamMime.isEmpty,
           !LocalAudioCacheProxy.StreamEntry.isGenericMime(upstreamMime)
               || LocalAudioCacheProxy.StreamEntry.isGenericMime(knownMime) {
            mime = upstreamMime
        } else {
            mime = knownMime
        }
        let contentRange = http.value(forHTTPHeaderField: "Content-Range")
        let contentLengthHeader = http.value(forHTTPHeaderField: "Content-Length").flatMap(Int64.init)

        var startOffset: Int64 = request.rangeStart ?? 0
        var totalLength: Int64?
        if let contentRange, let parsed = LocalProxyHTTPRequest.parseContentRange(contentRange) {
            startOffset = parsed.start
            totalLength = parsed.total
        } else if status == 200, let len = contentLengthHeader, len > 0 {
            startOffset = 0
            totalLength = len
        }

        if status == 200 || status == 206 {
            entry.updateMetadata(totalLength: totalLength, contentType: mime)
        }

        if tailMode != nil {
            // Headers were already sent before streaming the cached local prefix.
            // If upstream returns a non-success status or starts past our stitch boundary, abort cleanly.
            guard (status == 200 || status == 206), startOffset <= (tailMode?.expectedStart ?? 0) else {
                completionHandler(.cancel)
                finish(error: true)
                return
            }
        }

        lock.lock()
        writeOffset = startOffset
        shouldCacheBody = (status == 200 || status == 206) && request.method == "GET"
        let isCancelled = cancelled
        lock.unlock()

        guard !isCancelled else {
            completionHandler(.cancel)
            return
        }

        if tailMode == nil {
            var lines = [
                "HTTP/1.1 \(status) \(HTTPURLResponse.localizedString(forStatusCode: status))",
                "Content-Type: \(mime)",
                "Accept-Ranges: bytes",
                "Connection: close"
            ]
            if let contentLengthHeader {
                lines.append("Content-Length: \(contentLengthHeader)")
            }
            if let contentRange {
                lines.append("Content-Range: \(contentRange)")
            }
            let headerBytes = Data((lines.joined(separator: "\r\n") + "\r\n\r\n").utf8)
            connection.send(content: headerBytes, completion: .contentProcessed { [weak self] err in
                if err != nil {
                    self?.cancel()
                }
            })
        }
        completionHandler(.allow)
    }

    func handleData(_ data: Data) {
        lock.lock()
        guard !cancelled else { lock.unlock(); return }
        let chunkStart = writeOffset
        let chunkEnd = chunkStart + Int64(data.count)
        writeOffset = chunkEnd
        let cacheIt = shouldCacheBody

        var forwardData: Data?
        var shouldStopAfterForward = false
        if let tail = tailMode {
            let wantStart = tail.expectedStart
            let wantEndExclusive = tail.expectedEnd + 1
            let overlapStart = max(chunkStart, wantStart)
            let overlapEnd = min(chunkEnd, wantEndExclusive)
            if overlapStart < overlapEnd {
                let sliceStart = Int(overlapStart - chunkStart)
                let sliceEnd = Int(overlapEnd - chunkStart)
                let sliced = data.subdata(in: sliceStart..<sliceEnd)
                tailBytesForwarded += Int64(sliced.count)
                forwardData = sliced
                if tailBytesForwarded >= tail.expectedLength {
                    shouldStopAfterForward = true
                }
            }
        } else {
            forwardData = data
        }
        var taskToSuspend: URLSessionDataTask?
        if let forwardData, !forwardData.isEmpty {
            if backpressure.enqueue(bytes: forwardData.count) {
                taskToSuspend = task
            }
        }
        lock.unlock()

        taskToSuspend?.suspend()

        if let forwardData, !forwardData.isEmpty {
            let sentCount = forwardData.count
            connection.send(content: forwardData, completion: .contentProcessed { [weak self] err in
                guard let self else { return }
                if err != nil {
                    self.cancel()
                    return
                }
                var taskToResume: URLSessionDataTask?
                self.lock.lock()
                if !self.cancelled, self.backpressure.complete(bytes: sentCount) {
                    taskToResume = self.task
                }
                self.lock.unlock()
                taskToResume?.resume()
            })
        }
        if cacheIt {
            entry.writeChunk(data, at: chunkStart)
        }
        if shouldStopAfterForward {
            finish(error: false, cancelTask: true)
        }
    }

    func handleComplete(error: Error?) {
        let incompleteTail: Bool
        lock.lock()
        if let tail = tailMode {
            incompleteTail = tailBytesForwarded < tail.expectedLength
        } else {
            incompleteTail = false
        }
        lock.unlock()
        finish(error: error != nil || incompleteTail)
    }

    private func finish(error: Bool, cancelTask: Bool = false) {
        lock.lock()
        guard !cancelled else { lock.unlock(); return }
        cancelled = true
        backpressure.reset()
        let activeTask = task
        task = nil
        lock.unlock()

        onRemove(taskID)
        if cancelTask {
            activeTask?.cancel()
        }
        if error {
            connection.cancel()
        } else {
            connection.send(content: nil, isComplete: true, completion: .contentProcessed { [connection] _ in
                connection.cancel()
            })
        }
    }
}

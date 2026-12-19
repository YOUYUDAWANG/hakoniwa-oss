import AVFoundation
import Foundation

/// 无缝分段音频写入器：
/// - 配合常驻 `AVAudioEngine` 输入 Tap 使用，10 分钟切段时**绝不停止麦克风硬件流或音频会话**，
///   消除后台 `UIBackgroundModes: [audio]` 在 `stop()/record()` 空窗期被 watchOS 挂起的风险；
/// - 自动将任意硬件输入采样率/声道（如 Ultra 2 的 `48kHz Float32`）重采样为 `16kHz` 单声道并编码为 `32kbps AAC (.m4a)`。
final class SeamlessAudioSegmentWriter: @unchecked Sendable {
    struct ActiveSegment: Sendable {
        let id: String
        let start: Date
        let url: URL
        var flagged: Bool
        var bookmarks: [Double] = []
    }

    struct CompletedSegment: Sendable {
        let sidecar: WatchSegmentSidecar
        let audioURL: URL
    }

    static let targetSampleRate: Double = 16_000
    static let minimumSegmentDuration: TimeInterval = 2.0

    static let aacSettings: [String: Any] = [
        AVFormatIDKey: Int(kAudioFormatMPEG4AAC),
        AVSampleRateKey: targetSampleRate,
        AVNumberOfChannelsKey: 1,
        AVEncoderBitRateKey: 32_000,
        AVEncoderAudioQualityKey: AVAudioQuality.medium.rawValue,
    ]

    private let segmentsDir: URL
    private let maxSegmentSeconds: TimeInterval
    private let targetFormat: AVAudioFormat
    private let queue = DispatchQueue(label: "org.hakoniwa.hibi.seamless-audio-writer", qos: .utility)

    private var converter: AVAudioConverter?
    private var converterInputFormat: AVAudioFormat?
    private var currentFile: AVAudioFile?
    private var currentSegment: ActiveSegment?
    private var isAcceptingBuffers = false
    private var writeToDisk = true

    var onAutoRotated: (@Sendable (CompletedSegment?, ActiveSegment) -> Void)?
    var onWriteError: (@Sendable (Error) -> Void)?
    /// 可选并行 16kHz 单声道帧旁路（供手表「抬腕即说」环形缓冲与环境噪声估算复用，绝不中断 24h 主录音流）
    var onPCM16kFrame: (@Sendable (_ samples: [Float], _ db: Float, _ now: Date) -> Void)?

    init(segmentsDir: URL, maxSegmentSeconds: TimeInterval = WatchTransfer.segmentSeconds) {
        self.segmentsDir = segmentsDir
        self.maxSegmentSeconds = maxSegmentSeconds
        self.targetFormat = AVAudioFormat(
            commonFormat: .pcmFormatFloat32,
            sampleRate: Self.targetSampleRate,
            channels: 1,
            interleaved: false
        )!
    }

    /// 打开首个 `.m4a` 分段并开始接收音频块
    @discardableResult
    func startNewSession(now: Date = Date()) throws -> ActiveSegment {
        try queue.sync {
            _ = closeCurrentLocked(now: now)
            writeToDisk = true
            let seg = try openNextLocked(now: now)
            isAcceptingBuffers = true
            return seg
        }
    }

    /// 仅开启 16kHz PCM 实时旁路，不落盘任何 24h 录音文件（供未开 24h 录音时的临时单句抬腕对讲使用）。
    func startStreamOnly() {
        queue.sync {
            writeToDisk = false
            isAcceptingBuffers = true
        }
    }

    /// 关闭临时单句旁路（不影响正常 24h 录音会话）。
    func stopStreamOnly() {
        queue.sync {
            guard !writeToDisk else { return }
            isAcceptingBuffers = false
            converter = nil
            converterInputFormat = nil
            writeToDisk = true
        }
    }

    /// 原子轮转到下一段（不中断 `AVAudioEngine`）
    func rotate(now: Date = Date()) throws -> (completed: CompletedSegment?, active: ActiveSegment) {
        try queue.sync {
            let done = closeCurrentLocked(now: now)
            let next = try openNextLocked(now: now)
            return (done, next)
        }
    }

    /// 结束当前录制会话并刷盘最后一段
    func stopSession(now: Date = Date()) -> CompletedSegment? {
        queue.sync {
            isAcceptingBuffers = false
            converter = nil
            converterInputFormat = nil
            return closeCurrentLocked(now: now)
        }
    }

    func setFlagged(_ flagged: Bool) {
        queue.sync {
            currentSegment?.flagged = flagged
        }
    }

    func markImportant() {
        queue.sync {
            currentSegment?.flagged = true
        }
    }

    /// 记录相对当前分段起点的精确秒级书签（精度 0.1s），同时自动置 `flagged = true`。
    @discardableResult
    func addBookmark(now: Date = Date()) -> Double? {
        queue.sync {
            guard var seg = currentSegment else { return nil }
            let offset = max(0, (now.timeIntervalSince(seg.start) * 10).rounded() / 10)
            seg.flagged = true
            seg.bookmarks.append(offset)
            currentSegment = seg
            return offset
        }
    }

    var activeSegmentSnapshot: ActiveSegment? {
        queue.sync { currentSegment }
    }

    /// 供 `AVAudioEngine.inputNode.installTap` 实时线程安全调用：
    /// 先拷贝输入缓冲快照，再投递至串行写盘队列完成重采样、AAC 编码、按需分贝计量与到点无缝切段。
    func append(
        buffer: AVAudioPCMBuffer,
        now: Date = Date(),
        computeLevel: Bool = false,
        levelHandler: (@Sendable (Float) -> Void)? = nil
    ) {
        guard buffer.frameLength > 0, let copied = Self.copyPCMBuffer(buffer) else { return }
        queue.async { [weak self] in
            guard let self, self.isAcceptingBuffers else { return }
            do {
                if self.writeToDisk && self.currentFile == nil {
                    _ = try self.openNextLocked(now: now)
                }
                let pcm16k = try self.convertToTargetLocked(copied)
                if pcm16k.frameLength > 0 {
                    if self.writeToDisk {
                        try self.currentFile?.write(from: pcm16k)
                    }
                    let db: Float? = (computeLevel || self.onPCM16kFrame != nil) ? Self.computeAveragePowerDB(pcm16k) : nil
                    if computeLevel, let levelHandler, let db {
                        levelHandler(WatchAudioMetering.normalizePower(db))
                    }
                    if let frameHook = self.onPCM16kFrame, let db, let ptr = pcm16k.floatChannelData?[0] {
                        let count = Int(pcm16k.frameLength)
                        let arr = Array(UnsafeBufferPointer(start: ptr, count: count))
                        frameHook(arr, db, now)
                    }
                }
                if self.writeToDisk, let cur = self.currentSegment, now.timeIntervalSince(cur.start) >= self.maxSegmentSeconds {
                    let done = self.closeCurrentLocked(now: now)
                    let next = try self.openNextLocked(now: now)
                    self.onAutoRotated?(done, next)
                }
            } catch {
                self.onWriteError?(error)
            }
        }
    }

    /// 仅供单元测试等待异步写盘队列排空
    func flushForTesting() {
        queue.sync {}
    }

    // MARK: - Queue-locked helpers

    private func openNextLocked(now: Date) throws -> ActiveSegment {
        try FileManager.default.createDirectory(at: segmentsDir, withIntermediateDirectories: true)
        let id = "watch-" + UUID().uuidString
        let url = WatchSegmentRecovery.audioURL(for: id, in: segmentsDir)
        let file = try AVAudioFile(
            forWriting: url,
            settings: Self.aacSettings,
            commonFormat: .pcmFormatFloat32,
            interleaved: false
        )
        let seg = ActiveSegment(id: id, start: now, url: url, flagged: false)
        currentFile = file
        currentSegment = seg
        return seg
    }

    private func closeCurrentLocked(now: Date) -> CompletedSegment? {
        guard let seg = currentSegment else {
            currentFile = nil
            return nil
        }
        // 置空 AVAudioFile 立即触发底层 ExtAudioFileDispose 刷入 AAC 尾部 moov 元数据
        currentFile = nil
        currentSegment = nil

        guard now.timeIntervalSince(seg.start) >= Self.minimumSegmentDuration else {
            WatchSegmentRecovery.removeCompletedSegment(audioURL: seg.url)
            return nil
        }
        let sidecar = WatchSegmentSidecar(
            id: seg.id,
            start: seg.start.timeIntervalSince1970,
            end: now.timeIntervalSince1970,
            flagged: seg.flagged,
            bookmarks: seg.bookmarks
        )
        try? WatchSegmentRecovery.writeSidecar(sidecar, in: segmentsDir)
        return CompletedSegment(sidecar: sidecar, audioURL: seg.url)
    }

    private func convertToTargetLocked(_ input: AVAudioPCMBuffer) throws -> AVAudioPCMBuffer {
        if input.format.sampleRate == targetFormat.sampleRate,
           input.format.channelCount == targetFormat.channelCount,
           input.format.commonFormat == .pcmFormatFloat32,
           !input.format.isInterleaved {
            return input
        }
        if converter == nil || converterInputFormat != input.format {
            guard let newConverter = AVAudioConverter(from: input.format, to: targetFormat) else {
                throw NSError(domain: "SeamlessAudioSegmentWriter", code: -1, userInfo: [NSLocalizedDescriptionKey: "无法创建音频重采样器"])
            }
            converter = newConverter
            converterInputFormat = input.format
        }
        let ratio = targetFormat.sampleRate / max(input.format.sampleRate, 1)
        let capacity = AVAudioFrameCount(ceil(Double(input.frameLength) * ratio) + 32)
        guard let output = AVAudioPCMBuffer(pcmFormat: targetFormat, frameCapacity: max(capacity, 64)) else {
            return input
        }
        var consumed = false
        var convError: NSError?
        _ = converter?.convert(to: output, error: &convError) { _, outStatus in
            if consumed {
                outStatus.pointee = .noDataNow
                return nil
            }
            consumed = true
            outStatus.pointee = .haveData
            return input
        }
        if let convError { throw convError }
        return output
    }

    private static func copyPCMBuffer(_ src: AVAudioPCMBuffer) -> AVAudioPCMBuffer? {
        guard let dst = AVAudioPCMBuffer(pcmFormat: src.format, frameCapacity: src.frameLength) else { return nil }
        dst.frameLength = src.frameLength
        let srcList = UnsafeMutableAudioBufferListPointer(UnsafeMutablePointer(mutating: src.audioBufferList))
        let dstList = UnsafeMutableAudioBufferListPointer(dst.mutableAudioBufferList)
        for i in 0..<min(srcList.count, dstList.count) {
            let bytes = min(Int(srcList[i].mDataByteSize), Int(dstList[i].mDataByteSize))
            if let s = srcList[i].mData, let d = dstList[i].mData, bytes > 0 {
                memcpy(d, s, bytes)
                dstList[i].mDataByteSize = UInt32(bytes)
            }
        }
        return dst
    }

    private static func computeAveragePowerDB(_ buffer: AVAudioPCMBuffer) -> Float {
        guard let ch = buffer.floatChannelData?[0], buffer.frameLength > 0 else { return -80 }
        let n = Int(buffer.frameLength)
        var sumSquares: Float = 0
        for i in 0..<n {
            let s = ch[i]
            sumSquares += s * s
        }
        let rms = sqrt(sumSquares / Float(n))
        guard rms > 1e-6 else { return -80 }
        return max(-80, min(0, 20 * log10(rms)))
    }
}

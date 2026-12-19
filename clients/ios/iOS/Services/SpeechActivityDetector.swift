import AVFoundation
import Foundation
import SoundAnalysis

enum SpeechActivityResult: Equatable {
    /// 全段最大 RMS 低于底噪门限（< -52 dBFS），快速能量短路判定纯静音
    case silent
    /// 有环境声能量（走路摩擦、电车轰鸣、键盘敲击等），但神经网络未检出人声
    case nonSpeech
    /// 检出有效人声，或用户主动打了重点星标强制保留
    case hasSpeech(speechSeconds: Double)

    var shouldUpload: Bool {
        if case .hasSpeech = self { return true }
        return false
    }
}

/// 基于快速 RMS 短路 + Apple Neural Engine `SoundAnalysis` 的本机离线语音活动检测（VAD）。
enum SpeechActivityDetector {
    /// 纯静音底噪门限（dBFS）：低于此值直接跳过神经网络推理
    static let silenceThresholdDBFS: Float = -52.0
    /// `SNClassifierIdentifier.version1` 人声标签最小置信度门限
    static let speechConfidenceThreshold: Double = 0.35

    private static let speechLabels: Set<String> = [
        "speech",
        "conversation",
        "narration",
        "monologue",
        "male_speech",
        "female_speech",
        "child_speech",
        "babbling",
        "whispering",
        "singing",
        "laughter",
        "giggle",
        "chuckle",
        "crying",
        "sigh",
        "shout",
        "yell",
        "screaming",
    ]

    static func analyze(url: URL, flagged: Bool = false) async -> SpeechActivityResult {
        if flagged {
            return .hasSpeech(speechSeconds: 0)
        }
        return await Task.detached(priority: .utility) {
            analyzeSynchronously(url: url)
        }.value
    }

    private static func analyzeSynchronously(url: URL) -> SpeechActivityResult {
        // 第 1 层：流式分块扫描峰值/RMS 能量，纯静音 0.02s 内短路返回
        let energy = scanAudioEnergy(url: url)
        guard energy.readable else {
            return energy.fileMissingOrEmpty ? .silent : .hasSpeech(speechSeconds: 0)
        }
        if energy.totalFrames == 0 || energy.maxWindowRMSdB < silenceThresholdDBFS {
            return .silent
        }

        // 第 2 层：Apple Neural Engine `SoundAnalysis` 语义人声分类
        do {
            let analyzer = try SNAudioFileAnalyzer(url: url)
            let request = try SNClassifySoundRequest(classifierIdentifier: .version1)
            let observer = SpeechWindowObserver(threshold: speechConfidenceThreshold, labels: speechLabels)
            try analyzer.add(request, withObserver: observer)
            analyzer.analyze()

            if let err = observer.failure {
                throw err
            }
            // 若音频过短不足一个分类窗口或模拟器未产出窗口，走语音能量保底（宁可多留不误杀真对话）
            guard observer.windowCount > 0 else {
                return fallbackByEnergy(activeSeconds: energy.activeEnergySeconds)
            }
            let totalSpeech = observer.mergedSpeechSeconds()
            if totalSpeech > 0 {
                let rounded = (totalSpeech * 100).rounded() / 100
                return .hasSpeech(speechSeconds: max(rounded, 0.01))
            }
            return .nonSpeech
        } catch {
            // 模拟器或极端系统状态分类器不可用：按活跃语音能量保底保留
            return fallbackByEnergy(activeSeconds: energy.activeEnergySeconds)
        }
    }

    private static func fallbackByEnergy(activeSeconds: Double) -> SpeechActivityResult {
        if activeSeconds >= 0.25 {
            let rounded = (activeSeconds * 100).rounded() / 100
            return .hasSpeech(speechSeconds: rounded)
        }
        return .nonSpeech
    }

    private struct EnergyScan {
        var readable: Bool
        var fileMissingOrEmpty: Bool
        var totalFrames: AVAudioFramePosition
        var maxWindowRMSdB: Float
        var activeEnergySeconds: Double
    }

    private static func scanAudioEnergy(url: URL) -> EnergyScan {
        guard FileManager.default.fileExists(atPath: url.path) else {
            return EnergyScan(readable: false, fileMissingOrEmpty: true, totalFrames: 0, maxWindowRMSdB: -160, activeEnergySeconds: 0)
        }
        let fileSize = (try? url.resourceValues(forKeys: [.fileSizeKey]).fileSize) ?? 0
        if fileSize == 0 {
            return EnergyScan(readable: false, fileMissingOrEmpty: true, totalFrames: 0, maxWindowRMSdB: -160, activeEnergySeconds: 0)
        }
        let audioFile: AVAudioFile
        do {
            audioFile = try AVAudioFile(forReading: url)
        } catch {
            return EnergyScan(readable: false, fileMissingOrEmpty: false, totalFrames: 0, maxWindowRMSdB: 0, activeEnergySeconds: 1)
        }
        let format = audioFile.processingFormat
        let sampleRate = max(format.sampleRate, 8000)
        let totalFrames = audioFile.length
        guard totalFrames > 0, format.channelCount > 0 else {
            return EnergyScan(readable: true, fileMissingOrEmpty: true, totalFrames: 0, maxWindowRMSdB: -160, activeEnergySeconds: 0)
        }

        let windowFrames = AVAudioFrameCount(max(Int(sampleRate * 0.5), 4096))
        guard let buffer = AVAudioPCMBuffer(pcmFormat: format, frameCapacity: windowFrames) else {
            return EnergyScan(readable: false, fileMissingOrEmpty: false, totalFrames: totalFrames, maxWindowRMSdB: 0, activeEnergySeconds: 1)
        }

        var maxDB: Float = -160.0
        var activeSeconds: Double = 0.0
        let channels = Int(format.channelCount)

        while audioFile.framePosition < totalFrames {
            buffer.frameLength = 0
            do {
                try audioFile.read(into: buffer, frameCount: windowFrames)
            } catch {
                break
            }
            let n = Int(buffer.frameLength)
            if n == 0 { break }

            if let channelData = buffer.floatChannelData {
                var sumSquares: Float = 0
                for ch in 0..<channels {
                    let ptr = channelData[ch]
                    var chSum: Float = 0
                    for i in 0..<n {
                        let s = ptr[i]
                        chSum += s * s
                    }
                    sumSquares += chSum / Float(channels)
                }
                let rms = sqrt(sumSquares / Float(n))
                let db = 20.0 * log10(max(rms, 1e-8))
                if db > maxDB { maxDB = db }
                if db >= -42.0 {
                    activeSeconds += Double(n) / sampleRate
                }
            }
        }

        return EnergyScan(
            readable: true,
            fileMissingOrEmpty: false,
            totalFrames: totalFrames,
            maxWindowRMSdB: maxDB,
            activeEnergySeconds: activeSeconds
        )
    }

    static func isSpeechLabel(_ identifier: String) -> Bool {
        let lower = identifier.lowercased()
        return speechLabels.contains(lower) || lower.contains("speech")
    }
}

private final class SpeechWindowObserver: NSObject, SNResultsObserving {
    private let threshold: Double
    private let labels: Set<String>
    private(set) var windowCount: Int = 0
    private(set) var failure: Error?
    private var intervals: [(Double, Double)] = []

    init(threshold: Double, labels: Set<String>) {
        self.threshold = threshold
        self.labels = labels
    }

    func request(_ request: SNRequest, didProduce result: SNResult) {
        guard let classification = result as? SNClassificationResult else { return }
        windowCount += 1
        let bestSpeech = classification.classifications
            .filter { labels.contains($0.identifier.lowercased()) || $0.identifier.lowercased().contains("speech") }
            .map(\.confidence)
            .max() ?? 0.0
        if bestSpeech >= threshold {
            let start = max(0, classification.timeRange.start.seconds)
            let dur = max(0, classification.timeRange.duration.seconds)
            let end = dur > 0 ? (start + dur) : (start + 0.5)
            intervals.append((start, end))
        }
    }

    func request(_ request: SNRequest, didFailWithError error: Error) {
        failure = error
    }

    func requestDidComplete(_ request: SNRequest) {}

    func mergedSpeechSeconds() -> Double {
        guard !intervals.isEmpty else { return 0 }
        let sorted = intervals.sorted { $0.0 < $1.0 }
        var total = 0.0
        var cur = sorted[0]
        for next in sorted.dropFirst() {
            if next.0 <= cur.1 {
                cur.1 = max(cur.1, next.1)
            } else {
                total += max(0, cur.1 - cur.0)
                cur = next
            }
        }
        total += max(0, cur.1 - cur.0)
        return total
    }
}

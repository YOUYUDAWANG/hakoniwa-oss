import AVFoundation
import Foundation
import Speech
import UIKit

/// 手机端台面「按住说话」单手语音对讲引擎 + 耳机可选播报虹夏简短回复。
@MainActor
final class VoiceDictationEngine: ObservableObject {
    static let shared = VoiceDictationEngine()

    @Published private(set) var isListening = false
    @Published private(set) var partialText = ""
    @Published var error: String?

    private var isStarting = false
    private var recognizer: SFSpeechRecognizer?
    private var recognitionRequest: SFSpeechAudioBufferRecognitionRequest?
    private var recognitionTask: SFSpeechRecognitionTask?
    private var audioEngine: AVAudioEngine?
    private let synthesizer = AVSpeechSynthesizer()

    /// 高频专属词库：大幅提升苹果原生识别对箱庭 / 研究室 / 煤炉 / 东京日常专有名词的命中率。
    static let personalizedContextualStrings: [String] = [
        "箱庭", "虹夏", "音栖", "年轮", "Buyna",
        "及川", "及川研", "早稻田", "高田马场", "新宿", "下北泽",
        "煤炉", "Mercari", "メルカリ便", "代购", "代行",
        "罗森", "Lawson", "全家", "FamilyMart", "7-11", "雅玛多", "黑猫", "邮局", "Suica", "PASMO",
        "华维", "日语急救", "查记忆",
    ]

    private init() {}

    func startListening(onPartial: @escaping (String) -> Void) async {
        guard !isListening, !isStarting else { return }
        isStarting = true
        defer { isStarting = false }
        error = nil
        partialText = ""

        let speechOK = await withCheckedContinuation { cont in
            SFSpeechRecognizer.requestAuthorization { status in
                cont.resume(returning: status == .authorized)
            }
        }
        guard speechOK else {
            error = "未开启语音识别权限"
            return
        }
        let micOK = await AVAudioApplication.requestRecordPermission()
        guard micOK else {
            error = "未开启麦克风权限"
            return
        }

        let rec = SFSpeechRecognizer(locale: Locale(identifier: "zh-CN")) ?? SFSpeechRecognizer()
        guard let rec, rec.isAvailable else {
            error = "当前无法启动语音识别"
            return
        }

        do {
            let session = AVAudioSession.sharedInstance()
            try session.setCategory(.playAndRecord, mode: .measurement, options: [.duckOthers, .defaultToSpeaker, .allowBluetoothHFP])
            try session.setActive(true, options: .notifyOthersOnDeactivation)

            let engine = AVAudioEngine()
            let request = SFSpeechAudioBufferRecognitionRequest()
            request.shouldReportPartialResults = true
            request.contextualStrings = Self.personalizedContextualStrings
            if rec.supportsOnDeviceRecognition {
                request.requiresOnDeviceRecognition = false
            }

            let input = engine.inputNode
            let format = input.outputFormat(forBus: 0)
            input.installTap(onBus: 0, bufferSize: 2048, format: format) { buffer, _ in
                request.append(buffer)
            }

            engine.prepare()
            try engine.start()

            recognizer = rec
            audioEngine = engine
            recognitionRequest = request
            isListening = true

            recognitionTask = rec.recognitionTask(with: request) { [weak self] result, err in
                Task { @MainActor [weak self] in
                    guard let self, self.recognitionRequest === request else { return }
                    if let result {
                        let text = result.bestTranscription.formattedString.trimmingCharacters(in: .whitespacesAndNewlines)
                        self.partialText = text
                        onPartial(text)
                    }
                    if err != nil {
                        self.stopListening()
                    }
                }
            }
        } catch {
            self.error = error.localizedDescription
            stopListening()
        }
    }

    /// 停止收音并返回最终转写文本
    @discardableResult
    func stopListening() -> String {
        let final = partialText.trimmingCharacters(in: .whitespacesAndNewlines)
        if let engine = audioEngine {
            engine.inputNode.removeTap(onBus: 0)
            engine.stop()
        }
        recognitionRequest?.endAudio()
        recognitionTask?.cancel()
        audioEngine = nil
        recognitionRequest = nil
        recognitionTask = nil
        isListening = false
        return final
    }

    /// 取消本次收音并丢弃已转写内容
    func cancelListening() {
        _ = stopListening()
        partialText = ""
    }

    /// 离线/本地把手表抬腕截出的短 `.m4a` 音频快速转成文字（不抢占麦克风，转完后由调用方删除临时文件）。
    func transcribeAudioFile(_ url: URL) async -> String? {
        let auth = SFSpeechRecognizer.authorizationStatus()
        if auth != .authorized {
            let granted = await withCheckedContinuation { cont in
                SFSpeechRecognizer.requestAuthorization { status in
                    cont.resume(returning: status == .authorized)
                }
            }
            guard granted else { return nil }
        }
        let rec = SFSpeechRecognizer(locale: Locale(identifier: "zh-CN")) ?? SFSpeechRecognizer()
        guard let rec, rec.isAvailable else { return nil }

        let request = SFSpeechURLRecognitionRequest(url: url)
        request.shouldReportPartialResults = false
        request.contextualStrings = Self.personalizedContextualStrings
        if rec.supportsOnDeviceRecognition {
            request.requiresOnDeviceRecognition = false
        }

        return await withCheckedContinuation { cont in
            var resumed = false
            var task: SFSpeechRecognitionTask?
            let finish: (String?) -> Void = { value in
                guard !resumed else { return }
                resumed = true
                task?.cancel()
                task = nil
                let cleaned = value?.trimmingCharacters(in: .whitespacesAndNewlines)
                cont.resume(returning: (cleaned?.isEmpty == false) ? cleaned : nil)
            }
            task = rec.recognitionTask(with: request) { result, error in
                if let result, result.isFinal {
                    finish(result.bestTranscription.formattedString)
                } else if error != nil {
                    finish(result?.bestTranscription.formattedString)
                }
            }
            let timeoutSec: Double = (UIApplication.shared.applicationState == .active) ? 8.0 : 4.5
            DispatchQueue.main.asyncAfter(deadline: .now() + timeoutSec) {
                finish(nil)
            }
        }
    }

    /// 仅当佩戴耳机（蓝牙/有线）且用户开启耳机语音播报时，轻声读出虹夏简短回复。
    func speakReplyIfHeadphonesConnected(_ text: String, enabled: Bool) {
        guard enabled else { return }
        let cleaned = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !cleaned.isEmpty, Self.hasExternalHeadphonesConnected() else { return }
        let brief = String(cleaned.prefix(120))
        if synthesizer.isSpeaking { synthesizer.stopSpeaking(at: .immediate) }
        let utter = AVSpeechUtterance(string: brief)
        utter.voice = AVSpeechSynthesisVoice(language: "zh-CN")
        utter.rate = AVSpeechUtteranceDefaultSpeechRate * 1.04
        synthesizer.speak(utter)
    }

    static func hasExternalHeadphonesConnected() -> Bool {
        let outputs = AVAudioSession.sharedInstance().currentRoute.outputs
        return outputs.contains { out in
            switch out.portType {
            case .bluetoothA2DP, .bluetoothHFP, .bluetoothLE, .headphones, .usbAudio:
                return true
            default:
                return false
            }
        }
    }
}

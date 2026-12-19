import AVFoundation
import Foundation

/// 快捷键「温润圆木」原生低延迟音频引擎（用户 2026-11-26 选定方案 C）。
/// WKWebView 里的 WebAudio 走 WebKit GPU 进程且闲置会挂起 CoreAudio，切页 ViewTransition 时可拖慢近 1 秒；
/// 改由宿主进程 AVAudioEngine 预渲染立体声 PCM 缓冲并保活 4 路复音节点，按键到出声约 2ms，完全跟手。
final class WoodSfx {
    static let shared = WoodSfx()

    private let sampleRate: Double = 48_000
    private let format: AVAudioFormat
    private let engine = AVAudioEngine()
    private let voices: [AVAudioPlayerNode]
    private var nextVoice = 0
    // 与 space-sfx.js 一致，按 POSTURES 顺序从 A3 起排列。
    private let notes: [Double] = [
        220.0, 246.94, 277.18, 329.63, 369.99,
        440.0, 493.88, 554.37, 659.25, 739.99,
        880.0, 987.77, 1108.73, 1318.51, 1479.98,
    ]
    private let baseGain: Double = 0.251 // 约 -12 dBFS，与用户拍板试听样片一致

    private var buffers: [String: AVAudioPCMBuffer] = [:]
    private var configured = false
    private var idleTimer: DispatchWorkItem?
    private var lastPlayUptime: TimeInterval = 0

    private init() {
        format = AVAudioFormat(standardFormatWithSampleRate: sampleRate, channels: 2)!
        voices = (0..<4).map { _ in AVAudioPlayerNode() }
        NotificationCenter.default.addObserver(
            forName: .AVAudioEngineConfigurationChange,
            object: engine,
            queue: .main
        ) { [weak self] _ in
            self?.handleConfigChange()
        }
    }

    /// 启动时在后台预渲染所有切页音与 back / open / tap 的缓冲。
    func warm() {
        guard buffers.isEmpty else { return }
        DispatchQueue.global(qos: .userInitiated).async { [weak self] in
            guard let self else { return }
            let built = self.buildAllBuffers()
            DispatchQueue.main.async {
                self.buffers = built
                self.ensureEngineConfigured()
            }
        }
    }

    func play(kind: String, index: Int = 0, duck: Bool = false) {
        let now = ProcessInfo.processInfo.systemUptime
        if now - lastPlayUptime < 0.020 { return }
        lastPlayUptime = now

        if buffers.isEmpty {
            buffers = buildAllBuffers()
        }
        ensureEngineConfigured()
        if !engine.isRunning {
            do { try engine.start() } catch { return }
        }

        let key: String
        if kind == "back" || kind == "open" || kind == "tap" {
            key = kind
        } else {
            let slot = min(max(0, index), notes.count - 1)
            key = "tab:\(slot)"
        }
        guard let buf = buffers[key] else { return }

        let voice = voices[nextVoice]
        nextVoice = (nextVoice + 1) % voices.count
        voice.volume = duck ? 0.58 : 1.0
        voice.scheduleBuffer(buf, at: nil, options: .interrupts, completionHandler: nil)
        if !voice.isPlaying {
            voice.play()
        }
        scheduleIdlePause()
    }

    private func ensureEngineConfigured() {
        guard !configured else { return }
        for v in voices {
            engine.attach(v)
            engine.connect(v, to: engine.mainMixerNode, format: format)
        }
        engine.prepare()
        configured = true
    }

    private func handleConfigChange() {
        idleTimer?.cancel()
        idleTimer = nil
        if engine.isRunning { engine.pause() }
        engine.prepare()
    }

    private func scheduleIdlePause() {
        idleTimer?.cancel()
        let item = DispatchWorkItem { [weak self] in
            guard let self else { return }
            for v in self.voices where v.isPlaying { v.stop() }
            if self.engine.isRunning { self.engine.pause() }
        }
        idleTimer = item
        DispatchQueue.main.asyncAfter(deadline: .now() + 15.0, execute: item)
    }

    // MARK: 物理建模圆木合成（与 C-warm-wood 样片参数完全一致）

    private struct NoteSpec {
        let freq: Double
        let soft: Bool
        let gain: Double
        let pan: Double
        let delay: Double
    }

    private func buildAllBuffers() -> [String: AVAudioPCMBuffer] {
        var map: [String: AVAudioPCMBuffer] = [:]
        for i in 0..<notes.count {
            let pan = -0.14 + (Double(i) / Double(notes.count - 1)) * 0.28
            map["tab:\(i)"] = renderStereo([NoteSpec(freq: notes[i], soft: false, gain: 0.95, pan: pan, delay: 0)])
        }
        map["back"] = renderStereo([
            NoteSpec(freq: 392.0, soft: true, gain: 0.86, pan: 0, delay: 0),
            NoteSpec(freq: 329.63, soft: true, gain: 0.72, pan: 0, delay: 0.055),
        ])
        map["open"] = renderStereo([
            NoteSpec(freq: 440.0, soft: false, gain: 0.84, pan: -0.06, delay: 0),
            NoteSpec(freq: 587.33, soft: false, gain: 0.92, pan: 0.06, delay: 0.048),
        ])
        map["tap"] = renderStereo([
            NoteSpec(freq: 554.37, soft: true, gain: 0.85, pan: 0, delay: 0),
        ])
        return map
    }

    private func biquadLp(_ samples: [Double], f0: Double, q: Double) -> [Double] {
        let w0 = 2.0 * Double.pi * f0 / sampleRate
        let cw = cos(w0), sw = sin(w0)
        let alpha = sw / (2.0 * q)
        let a0 = 1.0 + alpha
        let b0 = ((1.0 - cw) / 2.0) / a0
        let b1 = (1.0 - cw) / a0
        let b2 = b0
        let a1 = (-2.0 * cw) / a0
        let a2 = (1.0 - alpha) / a0

        var out = [Double](repeating: 0, count: samples.count)
        var x1 = 0.0, x2 = 0.0, y1 = 0.0, y2 = 0.0
        for i in 0..<samples.count {
            let x0 = samples[i]
            let y0 = b0 * x0 + b1 * x1 + b2 * x2 - a1 * y1 - a2 * y2
            out[i] = y0
            x2 = x1; x1 = x0
            y2 = y1; y1 = y0
        }
        return out
    }

    private func renderWoodMono(freq: Double, soft: Bool, seed: UInt32) -> [Double] {
        let n = max(1, Int(sampleRate * 0.14))
        var out = [Double](repeating: 0, count: n)

        let burstN = max(2, Int(sampleRate * 0.005))
        var state = seed
        var rawBurst = [Double](repeating: 0, count: burstN)
        for i in 0..<burstN {
            state = state &+ 0x6D2B_79F5
            var t = (state ^ (state >> 15)) &* (1 | state)
            t = (t &+ ((t ^ (t >> 7)) &* (61 | t))) ^ t
            let r = Double(t ^ (t >> 14)) / 4_294_967_296.0
            let env = pow(sin(Double.pi * Double(i) / Double(burstN - 1)), 1.5)
            rawBurst[i] = (r * 2.0 - 1.0) * env
        }
        let burst = biquadLp(rawBurst, f0: soft ? 1400.0 : 1850.0, q: 0.85)
        let burstGain = soft ? 0.20 : 0.28
        for i in 0..<min(n, burst.count) {
            out[i] += burst[i] * burstGain
        }

        let tau1 = soft ? 0.032 : 0.036
        let twoPi = 2.0 * Double.pi
        for i in 0..<n {
            let t = Double(i) / sampleRate
            let att = min(1.0, t / 0.0018)
            let fDrop = freq * (1.0 + 0.03 * exp(-t / 0.004))
            let e1 = att * exp(-t / tau1)
            let e2 = att * exp(-t / 0.009)
            let e3 = att * exp(-t / 0.016)
            out[i] += 0.78 * e1 * sin(twoPi * fDrop * t)
                + 0.18 * e2 * sin(twoPi * (freq * 3.92) * t)
                + 0.12 * e3 * sin(twoPi * (freq * 2.0) * t)
        }
        return biquadLp(out, f0: 3600.0, q: 0.707)
    }

    private func renderStereo(_ specs: [NoteSpec]) -> AVAudioPCMBuffer {
        var totalDur = 0.0
        for s in specs { totalDur = max(totalDur, s.delay + 0.18) }
        let n = max(1, Int(sampleRate * totalDur))
        var left = [Double](repeating: 0, count: n)
        var right = [Double](repeating: 0, count: n)

        for (idx, s) in specs.enumerated() {
            let seed = UInt32(31 + Int(s.freq.rounded()) + idx * 7)
            let mono = renderWoodMono(freq: s.freq, soft: s.soft, seed: seed)
            let off = Int(s.delay * sampleRate)
            let gl = s.gain * sqrt(0.5 * (1.0 - s.pan))
            let gr = s.gain * sqrt(0.5 * (1.0 + s.pan))
            let end = min(n, off + mono.count)
            if off < end {
                for i in max(0, off)..<end {
                    let v = mono[i - off]
                    left[i] += v * gl
                    right[i] += v * gr
                }
            }
        }

        let taps: [(Double, Double, Double)] = [(0.009, 0.45, 0.30), (0.017, 0.25, 0.42), (0.029, 0.22, 0.18)]
        var rl = [Double](repeating: 0, count: n)
        var rr = [Double](repeating: 0, count: n)
        for (dSec, wl, wr) in taps {
            let d = Int(dSec * sampleRate)
            if d < n {
                for i in d..<n {
                    rl[i] += left[i - d] * wl
                    rr[i] += right[i - d] * wr
                }
            }
        }
        let fl = biquadLp(rl, f0: 2800.0, q: 0.707)
        let fr = biquadLp(rr, f0: 2800.0, q: 0.707)
        var peak = 1e-6
        for i in 0..<n {
            left[i] += fl[i] * 0.09
            right[i] += fr[i] * 0.09
            peak = max(peak, max(abs(left[i]), abs(right[i])))
        }
        let norm = baseGain / peak
        let buf = AVAudioPCMBuffer(pcmFormat: format, frameCapacity: AVAudioFrameCount(n))!
        buf.frameLength = AVAudioFrameCount(n)
        let chL = buf.floatChannelData![0]
        let chR = buf.floatChannelData![1]
        for i in 0..<n {
            chL[i] = Float(max(-1.0, min(1.0, left[i] * norm)))
            chR[i] = Float(max(-1.0, min(1.0, right[i] * norm)))
        }
        return buf
    }
}

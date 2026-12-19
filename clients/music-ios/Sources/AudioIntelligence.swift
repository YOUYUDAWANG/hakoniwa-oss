import AVFoundation
import Foundation

#if canImport(MusicUnderstanding)
import MusicUnderstanding
#endif

/// Shared ReplayGain / LUFS loudness normalizer targeting a unified `-14.0 LUFS` reference across
/// ReplayGain-tagged library files, on-device analyzed tracks, and untagged online streams.
///
/// ReplayGain 2.0 tags are referenced to `-18.0 LUFS`, so aligning them to `-14.0 LUFS` applies a
/// `+4.0 dB` offset (capped at `0 dB` / `1.0` linear because `AVAudioMix` cannot amplify above unity
/// without clipping). Untagged online streams receive a gentle `-3.5 dB` protective trim so mixing
/// lossless library tracks with untagged online songs stays smooth and never blasts the user's ears.
enum LoudnessNormalizer {
    static let targetLUFS: Double = -14.0
    static let replayGainReferenceLUFS: Double = -18.0
    /// Aligns ReplayGain 2.0 (`-18 LUFS`) up to the unified `-14 LUFS` target (`+4.0 dB`).
    static let replayGainAlignmentDB: Double = targetLUFS - replayGainReferenceLUFS
    /// Protective attenuation for untagged online tracks (typically mastered around -10 to -11 LUFS).
    static let untaggedOnlineFallbackDB: Double = -3.5
    /// Mild protective attenuation for untagged library tracks before on-device LUFS analysis finishes.
    static let untaggedLibraryFallbackDB: Double = -2.5
    static let minGainDB: Double = -12.0
    static let minLinearGain: Float = 0.25

    static func linearGain(integratedLUFS: Float?, peakDB: Float? = nil) -> Float? {
        guard let lufs = integratedLUFS, lufs.isFinite, lufs > -60, lufs < 0 else { return nil }
        let deltaDB = min(0.0, max(minGainDB, targetLUFS - Double(lufs)))
        var linear = pow(10.0, deltaDB / 20.0)
        if let peak = peakDB, peak.isFinite {
            let maxLinear = pow(10.0, max(minGainDB, -0.5 - Double(peak)) / 20.0)
            linear = min(linear, maxLinear)
        }
        return Float(min(1.0, max(Double(minLinearGain), linear)))
    }

    static func linearGain(
        song: Song,
        preferAlbumGain: Bool,
        analyzedFallbackLinear: Float? = nil
    ) -> Float? {
        let gainDB: Double?
        let peak: Double?
        if preferAlbumGain, let ag = song.albumGain, ag.isFinite {
            gainDB = ag
            peak = song.albumPeak ?? song.trackPeak
        } else if let tg = song.trackGain, tg.isFinite {
            gainDB = tg
            peak = song.trackPeak
        } else if let ag = song.albumGain, ag.isFinite {
            gainDB = ag
            peak = song.albumPeak
        } else {
            gainDB = nil
            peak = nil
        }

        if let gainDB {
            let effectiveDB = min(0.0, max(minGainDB, gainDB + replayGainAlignmentDB))
            var linear = pow(10.0, effectiveDB / 20.0)
            if let peak, peak.isFinite, peak > 0 {
                linear = min(linear, 1.0 / peak)
            }
            return Float(min(1.0, max(Double(minLinearGain), linear)))
        }
        if let analyzedFallbackLinear, analyzedFallbackLinear.isFinite {
            return min(1.0, max(minLinearGain, analyzedFallbackLinear))
        }
        let fallbackDB = song.isOnline ? untaggedOnlineFallbackDB : untaggedLibraryFallbackDB
        let fallbackLinear = Float(pow(10.0, fallbackDB / 20.0))
        return min(1.0, max(minLinearGain, fallbackLinear))
    }
}

/// On-device & server-backed audio intelligence.
/// Supplies integrated LUFS loudness normalization, BPM / beat grid for rhythmic backdrop pulses,
/// and structural outro detection for smooth AutoMix transitions.
struct AudioTrackIntelligence: Equatable, Sendable {
    let songID: String
    let integratedLUFS: Float?
    let peakDB: Float?
    let bpm: Float?
    let beatSeconds: [Double]
    let outroStartSeconds: Double?
    let sectionStarts: [Double]

    init(
        songID: String,
        integratedLUFS: Float?,
        peakDB: Float?,
        bpm: Float?,
        beatSeconds: [Double],
        outroStartSeconds: Double?,
        sectionStarts: [Double] = []
    ) {
        self.songID = songID
        self.integratedLUFS = integratedLUFS
        self.peakDB = peakDB
        self.bpm = bpm
        self.beatSeconds = beatSeconds
        self.outroStartSeconds = outroStartSeconds
        self.sectionStarts = sectionStarts
    }

    /// Computes a linear ReplayGain-equivalent volume scalar targeting the unified -14 LUFS ceiling.
    var normalizationGain: Float? {
        LoudnessNormalizer.linearGain(integratedLUFS: integratedLUFS, peakDB: peakDB)
    }

    /// Synthesizes immediate BPM-driven rhythm intelligence from backend `music_audio_features`
    /// so iOS 18/26 and macOS devices get live beat pulses even for streamed tracks.
    static func fromServerFeatures(song: Song) -> AudioTrackIntelligence? {
        guard let bpm = song.bpm, bpm.isFinite, bpm >= 40, bpm <= 220 else { return nil }
        return AudioTrackIntelligence(
            songID: song.id,
            integratedLUFS: nil,
            peakDB: nil,
            bpm: Float(bpm),
            beatSeconds: [],
            outroStartSeconds: nil,
            sectionStarts: []
        )
    }

    /// Returns a smooth 0...1 rhythmic pulse synchronized to the nearest analyzed beat (or BPM fallback).
    func beatPulse(at seconds: Double) -> Double {
        guard seconds.isFinite, seconds >= 0 else { return 0 }
        if !beatSeconds.isEmpty {
            // Binary search nearest preceding beat
            var lo = 0, hi = beatSeconds.count - 1
            while lo < hi {
                let mid = (lo + hi + 1) / 2
                if beatSeconds[mid] <= seconds { lo = mid } else { hi = mid - 1 }
            }
            let delta = seconds - beatSeconds[lo]
            if delta >= 0 && delta < 0.36 {
                return exp(-delta * 7.5)
            }
            return 0
        }
        if let bpm, bpm >= 40, bpm <= 220 {
            let period = 60.0 / Double(bpm)
            let phase = seconds.truncatingRemainder(dividingBy: period) / period
            return exp(-phase * 5.0)
        }
        return 0
    }
}

actor AudioIntelligenceEngine {
    static let shared = AudioIntelligenceEngine()
    private var cache: [String: AudioTrackIntelligence] = [:]

    func cached(for songID: String) -> AudioTrackIntelligence? {
        cache[songID]
    }

    func analyze(songID: String, localURL: URL) async -> AudioTrackIntelligence? {
        if let hit = cache[songID] { return hit }
        guard localURL.isFileURL else { return nil }

        #if canImport(MusicUnderstanding)
        if #available(iOS 27.0, macOS 27.0, *) {
            do {
                let asset = AVURLAsset(url: localURL)
                let session = try await MusicUnderstandingSession(asset: asset)
                let result = try await session.analyze(for: [.loudness, .rhythm, .structure])

                let lufs = result.loudness?.integrated.value
                let peak = result.loudness?.peak.value
                let bpm = result.rhythm?.beatsPerMinute
                let beats: [Double] = (result.rhythm?.beats ?? []).compactMap {
                    let s = $0.seconds
                    return s.isFinite && s >= 0 ? s : nil
                }

                // Identify structural section boundaries (for scrub chorus ticks) & final section as AutoMix outro
                var outroStart: Double?
                var sectionsList: [Double] = []
                if let sections = result.structure?.sections {
                    for sec in sections {
                        let s = sec.start.seconds
                        guard s.isFinite && s >= 4.0 else { continue }
                        if sectionsList.last.map({ s - $0 >= 4.0 }) ?? true {
                            sectionsList.append(s)
                        }
                    }
                    if sections.count >= 2, let last = sections.last {
                        let start = last.start.seconds
                        let dur = last.duration.seconds
                        if start.isFinite && dur.isFinite && dur >= 4.0 && dur <= 35.0 {
                            outroStart = start
                        }
                    }
                }

                let intel = AudioTrackIntelligence(
                    songID: songID,
                    integratedLUFS: lufs,
                    peakDB: peak,
                    bpm: bpm,
                    beatSeconds: beats,
                    outroStartSeconds: outroStart,
                    sectionStarts: sectionsList
                )
                cache[songID] = intel
                return intel
            } catch {
                return nil
            }
        }
        #endif
        return nil
    }
}

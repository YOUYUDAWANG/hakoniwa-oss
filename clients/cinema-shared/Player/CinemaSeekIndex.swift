import Foundation
#if !READER_CHECK
import CinemaCues
#endif

/// Read Matroska cues through the bundled FFmpeg, from memory only. Missing
/// bytes end the probe. Playback always uses mpv's own exact seek decision.
struct CinemaSeekIndex {
    struct Point {
        let time: Double
        let offset: Int64
    }
    let points: [Point]

    func offset(at seconds: Double) -> Int64? {
        guard seconds.isFinite, seconds >= 0 else { return nil }
        var lo = 0, hi = points.count
        while lo < hi {
            let mid = (lo + hi) / 2
            if points[mid].time <= seconds { lo = mid + 1 } else { hi = mid }
        }
        return lo == 0 ? nil : points[lo - 1].offset
    }

    #if !READER_CHECK
    static func parse(length: Int64, regions: [(Int64, Data)]) -> CinemaSeekIndex? {
        guard let head = regions.first(where: { $0.0 == 0 })?.1,
              let tail = regions.first(where: { $0.0 == length - Int64($0.1.count) })?.1 else { return nil }
        var output: UnsafeMutablePointer<CinemaCue>?
        let count = head.withUnsafeBytes { h in
            tail.withUnsafeBytes { t in
                cinema_read_cues(h.bindMemory(to: UInt8.self).baseAddress, Int64(h.count),
                                 t.bindMemory(to: UInt8.self).baseAddress, Int64(t.count), length, &output)
            }
        }
        defer { free(output) }
        guard count > 1, let output else { return nil }
        return CinemaSeekIndex(points: UnsafeBufferPointer(start: output, count: Int(count)).map {
            Point(time: $0.time, offset: $0.offset)
        })
    }
    #else
    // The standalone loopback reader check does not link MPVKit.
    static func parse(length: Int64, regions: [(Int64, Data)]) -> CinemaSeekIndex? { nil }
    #endif
}

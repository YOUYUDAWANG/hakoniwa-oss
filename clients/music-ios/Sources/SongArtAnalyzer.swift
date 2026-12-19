import SwiftUI
import Vision
#if canImport(UIKit)
import UIKit
#elseif canImport(AppKit)
import AppKit
#endif

enum LyricTypography {
    static func mincho(size: CGFloat, bold: Bool = true) -> Font {
        if let font = namedMincho(size: size, bold: bold) {
            return .custom(font.fontName, size: size)
        }
        return .system(size: size, weight: bold ? .semibold : .regular, design: .serif)
    }

    static func minchoUIFont(size: CGFloat) -> PlatformFont {
        if let font = namedMincho(size: size, bold: true) { return font }
        let system = PlatformFont.systemFont(ofSize: size, weight: .semibold)
        #if canImport(UIKit)
        return UIFont(descriptor: system.fontDescriptor.withDesign(.serif) ?? system.fontDescriptor, size: size)
        #elseif canImport(AppKit)
        let desc = system.fontDescriptor.withDesign(.serif) ?? system.fontDescriptor
        return NSFont(descriptor: desc, size: size) ?? system
        #endif
    }

    private static func namedMincho(size: CGFloat, bold: Bool) -> PlatformFont? {
        let primary = bold ? "HiraginoMinchoProN-W6" : "HiraginoMinchoProN-W3"
        let fallback = bold ? "STSongti-SC-Bold" : "STSongti-SC-Regular"
        return PlatformFont(name: primary, size: size) ?? PlatformFont(name: fallback, size: size)
    }
}

/// Quiet, very bright painting regions use charcoal ink. Other regions use warm white.
enum LyricInkTheme: Equatable, Sendable {
    case warmWhite
    case charcoalInk

    var primaryColor: Color {
        switch self {
        case .warmWhite: Color(red: 1.0, green: 0.992, blue: 0.973) // Hakoniwa #FFFDF8
        case .charcoalInk: Color(red: 0.11, green: 0.106, blue: 0.098) // PinPix warm charcoal #1C1B19
        }
    }

    var unlitOpacity: Double {
        switch self {
        case .warmWhite: 0.56 // Matches Hakoniwa space-music.css velvet unlit luminance
        case .charcoalInk: 0.34
        }
    }

    var translationColor: Color {
        switch self {
        case .warmWhite: Color(red: 1.0, green: 0.976, blue: 0.933).opacity(0.80)
        case .charcoalInk: Color(red: 0.14, green: 0.133, blue: 0.122).opacity(0.74)
        }
    }

    var shadowColor: Color {
        switch self {
        case .warmWhite: Color.black.opacity(0.46)
        case .charcoalInk: Color(red: 1.0, green: 0.99, blue: 0.965).opacity(0.48)
        }
    }

    var glowColor: Color {
        switch self {
        case .warmWhite: Color(red: 1.0, green: 0.973, blue: 0.910) // Hakoniwa rgba(255, 248, 232)
        case .charcoalInk: Color(red: 1.0, green: 0.985, blue: 0.95)
        }
    }
}

enum ArtQuietEdge: Equatable, Sendable {
    case trailing
    case leading
}

/// Spatial anchor candidates across the full 9:19.5 canvas so kinetic lyrics use open sky, walls,
/// and foreground margins rather than ping-ponging between two corners.
enum ArtAnchorZone: String, CaseIterable, Equatable, Hashable, Sendable {
    case topLeading
    case topCenter
    case topTrailing
    case midLeading
    case midTrailing
    case bottomLeading
    case bottomCenter
    case bottomTrailing

    var normalizedRect: CGRect {
        switch self {
        case .topLeading: CGRect(x: 0.05, y: 0.09, width: 0.50, height: 0.23)
        case .topCenter: CGRect(x: 0.12, y: 0.08, width: 0.76, height: 0.19)
        case .topTrailing: CGRect(x: 0.52, y: 0.09, width: 0.43, height: 0.40)
        case .midLeading: CGRect(x: 0.05, y: 0.42, width: 0.54, height: 0.22)
        case .midTrailing: CGRect(x: 0.41, y: 0.42, width: 0.54, height: 0.22)
        case .bottomLeading: CGRect(x: 0.05, y: 0.66, width: 0.78, height: 0.20)
        case .bottomCenter: CGRect(x: 0.10, y: 0.68, width: 0.80, height: 0.18)
        case .bottomTrailing: CGRect(x: 0.17, y: 0.66, width: 0.78, height: 0.20)
        }
    }

    var isTrailing: Bool {
        self == .topTrailing || self == .midTrailing || self == .bottomTrailing
    }

    var isCentered: Bool {
        self == .topCenter || self == .bottomCenter
    }

    var isBottomBand: Bool {
        self == .bottomLeading || self == .bottomCenter || self == .bottomTrailing
    }

    var veilCenter: UnitPoint {
        let r = normalizedRect
        return UnitPoint(x: r.midX, y: r.midY)
    }
}

struct ArtTintRGB: Equatable, Sendable {
    let r: Double
    let g: Double
    let b: Double

    static let warmNight = ArtTintRGB(r: 24 / 255.0, g: 19 / 255.0, b: 16 / 255.0)
}

struct ArtZoneMetrics: Equatable, Sendable {
    let busy: Double
    let luma: Double
    let tint: ArtTintRGB
    let ink: LyricInkTheme

    /// High-luminance busy area where warm paper protection helps without ever using a dark fog mask.
    var needsWarmPaperMist: Bool {
        luma >= 0.68 && busy >= 26
    }

    static let fallback = ArtZoneMetrics(
        busy: 14,
        luma: 0.42,
        tint: .warmNight,
        ink: .warmWhite
    )
}

/// Real-time optical composition profile for a single Song Art painting.
/// Strictly zero dialogue bubble slots (user iron law #2): prioritizes P0 face exclusion and P2 kinetic lyrics.
struct SongArtVisualProfile: Equatable, Sendable {
    let topSky: ArtZoneMetrics
    let bottomStage: ArtZoneMetrics
    let leftEdge: ArtZoneMetrics
    let rightEdge: ArtZoneMetrics
    let preferredEdge: ArtQuietEdge
    var zones: [ArtAnchorZone: ArtZoneMetrics] = [:]
    /// Primary subject/face attention region in normalized top-left coordinates (`0...1`), or `.null` if none.
    var subjectBox: CGRect = .null

    var activeEdgeMetrics: ArtZoneMetrics {
        preferredEdge == .trailing ? rightEdge : leftEdge
    }

    /// True only when the lower control stage itself is genuinely bright (watercolor/daylight paper).
    /// Prevents bright upper sky + dark lower foreground from turning bottom controls black-on-black.
    var isBrightBackdrop: Bool {
        bottomStage.ink == .charcoalInk || bottomStage.luma >= 0.66
    }

    var isBrightTopBackdrop: Bool {
        topSky.ink == .charcoalInk || topSky.luma >= 0.66
    }

    /// Quietest lyric anchor zone away from the detected face/subject box (used for framing safe-zone preview).
    var quietestLyricZone: ArtAnchorZone {
        ArtAnchorZone.allCases.min { quietPenalty(for: $0) < quietPenalty(for: $1) } ?? .bottomLeading
    }

    func metrics(for zone: ArtAnchorZone) -> ArtZoneMetrics {
        if let hit = zones[zone] { return hit }
        switch zone {
        case .topLeading: return leftEdge
        case .topCenter: return topSky
        case .topTrailing: return rightEdge
        case .midLeading: return leftEdge
        case .midTrailing: return rightEdge
        case .bottomLeading, .bottomCenter, .bottomTrailing: return bottomStage
        }
    }

    /// Lower score means calmer background and safer clearance away from the character's face/eyes.
    func quietPenalty(for zone: ArtAnchorZone, narrowVertical: Bool = false) -> Double {
        let m = metrics(for: zone)
        var score = m.busy
        if !subjectBox.isNull, subjectBox.width > 0.01, subjectBox.height > 0.01 {
            let zr: CGRect = {
                guard narrowVertical else { return zone.normalizedRect }
                let base = zone.normalizedRect
                return zone.isTrailing
                    ? CGRect(x: 0.62, y: base.minY, width: 0.34, height: base.height)
                    : CGRect(x: 0.04, y: base.minY, width: 0.34, height: base.height)
            }()
            let inter = zr.intersection(subjectBox)
            if !inter.isNull, inter.width > 0, inter.height > 0 {
                let zrArea = max(0.001, zr.width * zr.height)
                let overlapFrac = Double((inter.width * inter.height) / zrArea)
                let headBox = CGRect(
                    x: subjectBox.minX,
                    y: subjectBox.minY,
                    width: subjectBox.width,
                    height: min(subjectBox.height, 0.36)
                )
                let headInter = zr.intersection(headBox)
                let headFrac: Double = (!headInter.isNull && headInter.width > 0 && headInter.height > 0)
                    ? Double((headInter.width * headInter.height) / zrArea)
                    : 0
                score += overlapFrac * 85.0 + headFrac * 220.0
            }
        }
        return score
    }

    static let fallback = SongArtVisualProfile(
        topSky: .fallback,
        bottomStage: .fallback,
        leftEdge: .fallback,
        rightEdge: .fallback,
        preferredEdge: .trailing
    )
}

final class SongArtAnalyzer: @unchecked Sendable {
    static let shared = SongArtAnalyzer()

    private let lock = NSLock()
    private var cache: [String: SongArtVisualProfile] = [:]

    func cachedProfile(for key: String) -> SongArtVisualProfile? {
        lock.lock()
        defer { lock.unlock() }
        return cache[key]
    }

    private func storeProfile(_ profile: SongArtVisualProfile, for key: String) {
        lock.withLock {
            if cache.count > 64 { cache.removeAll(keepingCapacity: true) }
            cache[key] = profile
        }
    }

    static func cacheKey(
        artID: Int,
        serverLyricSide: String?,
        crop: ArtCropTransform,
        canvasSize: CGSize
    ) -> String {
        let s = Int(round(crop.scale * 100))
        let ox = Int(round(crop.offsetX * 100))
        let oy = Int(round(crop.offsetY * 100))
        let aspect = Int(round((max(1, canvasSize.width) / max(1, canvasSize.height)) * 100))
        return "art-\(artID)-\(serverLyricSide ?? "")-\(s)-\(ox)-\(oy)-\(aspect)"
    }

    static func storySceneCacheKey(
        sceneID: Int,
        imageID: Int?,
        canvasSize: CGSize
    ) -> String {
        let aspect = Int(round((max(1, canvasSize.width) / max(1, canvasSize.height)) * 100))
        return "story-scene-\(sceneID)-\(imageID ?? 0)-\(aspect)"
    }

    func analyze(
        image: PlatformImage,
        cacheKey: String,
        serverLyricSide: String?,
        crop: ArtCropTransform = .identity,
        canvasSize: CGSize = CGSize(width: 393, height: 852)
    ) async -> SongArtVisualProfile {
        if let hit = cachedProfile(for: cacheKey) { return hit }
        let profile = await Task.detached(priority: .utility) {
            Self.computeSync(image: image, serverLyricSide: serverLyricSide, crop: crop, canvasSize: canvasSize)
        }.value
        storeProfile(profile, for: cacheKey)
        return profile
    }

    static func computeSync(
        image: PlatformImage,
        serverLyricSide: String? = nil,
        crop: ArtCropTransform = .identity,
        canvasSize: CGSize = CGSize(width: 393, height: 852)
    ) -> SongArtVisualProfile {
        guard let cg = image.cgImageCompat else { return .fallback }
        let iw = CGFloat(cg.width)
        let ih = CGFloat(cg.height)
        let visibleCG: CGImage = {
            guard iw > 4, ih > 4, canvasSize.width > 4, canvasSize.height > 4 else { return cg }
            let layout = crop.layout(imageSize: CGSize(width: iw, height: ih), canvasSize: canvasSize)
            let rw = max(1, layout.renderedSize.width)
            let rh = max(1, layout.renderedSize.height)
            // Visible screen rect in rendered image coordinates (center = rw/2 - offset.width, rh/2 - offset.height).
            let visLeft = max(0, min(rw - canvasSize.width, (rw - canvasSize.width) * 0.5 - layout.offset.width))
            let visTop = max(0, min(rh - canvasSize.height, (rh - canvasSize.height) * 0.5 - layout.offset.height))
            let cropRect = CGRect(
                x: (visLeft / rw) * iw,
                y: (visTop / rh) * ih,
                width: (canvasSize.width / rw) * iw,
                height: (canvasSize.height / rh) * ih
            ).integral.intersection(CGRect(x: 0, y: 0, width: iw, height: ih))
            guard cropRect.width >= 8, cropRect.height >= 8 else { return cg }
            return cg.cropping(to: cropRect) ?? cg
        }()
        let w = 36
        let h = 72
        var rgba = [UInt8](repeating: 0, count: w * h * 4)
        let colorSpace = CGColorSpaceCreateDeviceRGB()
        guard let ctx = CGContext(
            data: &rgba,
            width: w,
            height: h,
            bitsPerComponent: 8,
            bytesPerRow: w * 4,
            space: colorSpace,
            bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue
        ) else {
            return .fallback
        }
        ctx.interpolationQuality = .low
        ctx.draw(visibleCG, in: CGRect(x: 0, y: 0, width: w, height: h))
        let visionBox = detectVisionSubjectBox(cgImage: visibleCG)
        return analyzePixels(
            rgba: rgba,
            width: w,
            height: h,
            serverLyricSide: serverLyricSide,
            detectedSubjectBox: visionBox
        )
    }

    private static func downsampledForVision(_ cgImage: CGImage, maxSide: Int = 256) -> CGImage {
        let iw = cgImage.width
        let ih = cgImage.height
        let longest = max(iw, ih)
        guard longest > maxSide, iw > 0, ih > 0 else { return cgImage }
        let scale = Double(maxSide) / Double(longest)
        let tw = max(16, Int((Double(iw) * scale).rounded()))
        let th = max(16, Int((Double(ih) * scale).rounded()))
        let colorSpace = CGColorSpaceCreateDeviceRGB()
        guard let ctx = CGContext(
            data: nil,
            width: tw,
            height: th,
            bitsPerComponent: 8,
            bytesPerRow: tw * 4,
            space: colorSpace,
            bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue
        ) else {
            return cgImage
        }
        ctx.interpolationQuality = .medium
        ctx.draw(cgImage, in: CGRect(x: 0, y: 0, width: tw, height: th))
        return ctx.makeImage() ?? cgImage
    }

    private static func detectVisionSubjectBox(cgImage: CGImage) -> CGRect? {
        let visionCG = downsampledForVision(cgImage, maxSide: 256)
        let handler = VNImageRequestHandler(cgImage: visionCG, options: [:])
        let faceReq = VNDetectFaceRectanglesRequest()
        let saliencyReq = VNGenerateAttentionBasedSaliencyImageRequest()
        try? handler.perform([faceReq, saliencyReq])

        var faceUnion = CGRect.null
        if let faces = faceReq.results, !faces.isEmpty {
            faceUnion = faces.reduce(CGRect.null) { acc, obs in
                let b = obs.boundingBox
                let topLeft = CGRect(x: b.minX, y: 1.0 - b.maxY, width: b.width, height: b.height)
                // Expand face box to protect forehead/hair above and neck/shoulders below
                let expanded = CGRect(
                    x: max(0, topLeft.minX - topLeft.width * 0.35),
                    y: max(0, topLeft.minY - topLeft.height * 0.55),
                    width: min(1.0, topLeft.width * 1.70),
                    height: min(1.0, topLeft.height * 2.20)
                ).intersection(CGRect(x: 0, y: 0, width: 1, height: 1))
                return acc.union(expanded)
            }
        }

        var saliencyBox = CGRect.null
        if let obs = saliencyReq.results?.first {
            let pb = obs.pixelBuffer
            CVPixelBufferLockBaseAddress(pb, .readOnly)
            defer { CVPixelBufferUnlockBaseAddress(pb, .readOnly) }
            let pw = CVPixelBufferGetWidth(pb)
            let ph = CVPixelBufferGetHeight(pb)
            let rowBytes = CVPixelBufferGetBytesPerRow(pb)
            if pw >= 8, ph >= 8, let base = CVPixelBufferGetBaseAddress(pb) {
                var maxVal: Float = 0
                for y in 0..<ph {
                    let row = base.advanced(by: y * rowBytes).assumingMemoryBound(to: Float.self)
                    for x in 0..<pw where row[x] > maxVal { maxVal = row[x] }
                }
                if maxVal > 0.15 {
                    let threshold = maxVal * 0.72
                    var minX = pw, maxX = -1, minY = ph, maxY = -1
                    for y in 0..<ph {
                        let row = base.advanced(by: y * rowBytes).assumingMemoryBound(to: Float.self)
                        for x in 0..<pw where row[x] >= threshold {
                            if x < minX { minX = x }
                            if x > maxX { maxX = x }
                            if y < minY { minY = y }
                            if y > maxY { maxY = y }
                        }
                    }
                    if maxX >= minX, maxY >= minY {
                        let normX = CGFloat(minX) / CGFloat(pw)
                        let normW = CGFloat(maxX - minX + 1) / CGFloat(pw)
                        let rawY = CGFloat(minY) / CGFloat(ph)
                        let normH = CGFloat(maxY - minY + 1) / CGFloat(ph)
                        let topLeftY: CGFloat = {
                            if let obj = obs.salientObjects?.first {
                                let expectedMidY = 1.0 - obj.boundingBox.midY
                                let candidateA = rawY + normH * 0.5
                                let candidateB = 1.0 - candidateA
                                return abs(candidateA - expectedMidY) <= abs(candidateB - expectedMidY) ? rawY : (1.0 - (rawY + normH))
                            }
                            return rawY
                        }()
                        saliencyBox = CGRect(x: normX, y: max(0, topLeftY), width: normW, height: normH)
                    }
                }
            }
            if saliencyBox.isNull, let salient = obs.salientObjects, !salient.isEmpty {
                let primary = salient.max(by: { $0.confidence < $1.confidence }) ?? salient[0]
                let b = primary.boundingBox
                saliencyBox = CGRect(x: b.minX, y: 1.0 - b.maxY, width: b.width, height: b.height)
            }
        }

        if !faceUnion.isNull && !saliencyBox.isNull {
            return faceUnion.union(saliencyBox).intersection(CGRect(x: 0, y: 0, width: 1, height: 1))
        }
        if !faceUnion.isNull, faceUnion.width > 0.02 { return faceUnion }
        if !saliencyBox.isNull, saliencyBox.width > 0.02 { return saliencyBox }
        return nil
    }

    /// Pure pixel grid analyzer (unit-testable without UIImage): evaluates multi-zone quietness,
    /// luminance, painting tint, warm-charcoal ink eligibility, and subject attention region.
    static func analyzePixels(
        rgba: [UInt8],
        width w: Int,
        height h: Int,
        serverLyricSide: String? = nil,
        detectedSubjectBox: CGRect? = nil
    ) -> SongArtVisualProfile {
        guard w >= 8, h >= 8, rgba.count >= w * h * 4 else { return .fallback }
        var lumaGrid = [Double](repeating: 0, count: w * h)
        for i in 0..<(w * h) {
            let r = Double(rgba[i * 4]) / 255.0
            let g = Double(rgba[i * 4 + 1]) / 255.0
            let b = Double(rgba[i * 4 + 2]) / 255.0
            lumaGrid[i] = 0.2126 * r + 0.7152 * g + 0.0722 * b
        }

        func measureZone(xFrac: ClosedRange<Double>, yFrac: ClosedRange<Double>) -> ArtZoneMetrics {
            let x0 = max(1, min(w - 2, Int(Double(w) * xFrac.lowerBound)))
            let x1 = max(x0 + 1, min(w - 1, Int(Double(w) * xFrac.upperBound)))
            let y0 = max(1, min(h - 2, Int(Double(h) * yFrac.lowerBound)))
            let y1 = max(y0 + 1, min(h - 1, Int(Double(h) * yFrac.upperBound)))

            var edgeSum = 0.0
            var lumSum = 0.0
            var lumSqSum = 0.0
            var rSum = 0.0
            var gSum = 0.0
            var bSum = 0.0
            var wtSum = 0.0
            var count = 0.0

            for y in y0..<y1 {
                for x in x0..<x1 {
                    let idx = y * w + x
                    let v = lumaGrid[idx]
                    let gx = abs(lumaGrid[idx + 1] - lumaGrid[idx - 1])
                    let gy = abs(lumaGrid[(y + 1) * w + x] - lumaGrid[(y - 1) * w + x])
                    edgeSum += gx + gy
                    lumSum += v
                    lumSqSum += v * v
                    count += 1

                    let wt = max(0.08, 1.0 - abs(v - 0.30) * 1.25)
                    rSum += Double(rgba[idx * 4]) * wt
                    gSum += Double(rgba[idx * 4 + 1]) * wt
                    bSum += Double(rgba[idx * 4 + 2]) * wt
                    wtSum += wt
                }
            }

            guard count > 0 else { return .fallback }
            let meanLuma = lumSum / count
            let variance = max(0, lumSqSum / count - meanLuma * meanLuma)
            let stdDev = sqrt(variance)
            let edgeScore = (edgeSum / count) * 100.0
            let busy = edgeScore + stdDev * 18.0

            let tint = ArtTintRGB(r: rSum / (255 * wtSum), g: gSum / (255 * wtSum), b: bSum / (255 * wtSum))
            let ink: LyricInkTheme = (meanLuma >= 0.72 || (meanLuma >= 0.66 && busy < 26)) ? .charcoalInk : .warmWhite
            return ArtZoneMetrics(busy: busy, luma: meanLuma, tint: tint, ink: ink)
        }

        let topSky = measureZone(xFrac: 0.08...0.92, yFrac: 0.11...0.39)
        let bottomStage = measureZone(xFrac: 0.08...0.92, yFrac: 0.60...0.85)
        let leftEdge = measureZone(xFrac: 0.04...0.36, yFrac: 0.16...0.78)
        let rightEdge = measureZone(xFrac: 0.64...0.96, yFrac: 0.16...0.78)

        var zoneMap: [ArtAnchorZone: ArtZoneMetrics] = [:]
        for zone in ArtAnchorZone.allCases {
            let r = zone.normalizedRect
            zoneMap[zone] = measureZone(
                xFrac: Double(r.minX)...Double(min(0.98, r.maxX)),
                yFrac: Double(r.minY)...Double(min(0.96, r.maxY))
            )
        }

        let subjectBox: CGRect = {
            if let detectedSubjectBox, !detectedSubjectBox.isNull { return detectedSubjectBox }
            // Fallback detail hotspot search across typical portrait head/torso region (y: 0.08...0.60).
            let winW = 0.36, winH = 0.24
            var bestScore = -1.0
            var bestRect = CGRect.null
            for stepY in 0...5 {
                let y = 0.08 + Double(stepY) * 0.06
                for stepX in 0...4 {
                    let x = 0.10 + Double(stepX) * 0.11
                    let m = measureZone(xFrac: x...(x + winW), yFrac: y...(y + winH))
                    if m.busy > bestScore {
                        bestScore = m.busy
                        bestRect = CGRect(x: x, y: y, width: winW, height: winH)
                    }
                }
            }
            let avgBusy = (topSky.busy + bottomStage.busy + leftEdge.busy + rightEdge.busy) * 0.25
            return bestScore > max(12.0, avgBusy * 1.18) ? bestRect : .null
        }()

        let preferredEdge: ArtQuietEdge = {
            if let side = serverLyricSide?.trimmingCharacters(in: .whitespacesAndNewlines).lowercased() {
                if side == "left" { return .leading }
                if side == "right" { return .trailing }
            }
            if !subjectBox.isNull, subjectBox.width > 0.04 {
                let leftRect = CGRect(x: 0.04, y: 0.14, width: 0.30, height: 0.64)
                let rightRect = CGRect(x: 0.66, y: 0.14, width: 0.30, height: 0.64)
                let leftOverlap = leftRect.intersection(subjectBox)
                let rightOverlap = rightRect.intersection(subjectBox)
                let lArea = leftOverlap.isNull ? 0 : Double(leftOverlap.width * leftOverlap.height)
                let rArea = rightOverlap.isNull ? 0 : Double(rightOverlap.width * rightOverlap.height)
                if abs(lArea - rArea) > 0.015 {
                    return lArea < rArea ? .leading : .trailing
                }
            }
            return (rightEdge.busy <= leftEdge.busy * 1.06) ? .trailing : .leading
        }()

        return SongArtVisualProfile(
            topSky: topSky,
            bottomStage: bottomStage,
            leftEdge: leftEdge,
            rightEdge: rightEdge,
            preferredEdge: preferredEdge,
            zones: zoneMap,
            subjectBox: subjectBox
        )
    }
}

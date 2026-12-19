import Nuke
import SwiftUI

/// Extracts a 4-color harmonious Apple Music-style palette from album artwork on a tiny 8x8 downsampled bitmap.
struct ArtworkPalette: Equatable, Sendable {
    let topLeading: Color
    let topTrailing: Color
    let bottomLeading: Color
    let bottomTrailing: Color
    let accentTint: Color
    /// Gentle high-key tint derived from the dominant hue for Album/Playlist detail headers (MeloX / Apple Music style).
    let softHeaderTint: Color
    /// Average relative luminance (0...1) of the source artwork so dark-stage backdrops adaptively dim bright covers.
    let averageLuminance: Double

    init(
        topLeading: Color,
        topTrailing: Color,
        bottomLeading: Color,
        bottomTrailing: Color,
        accentTint: Color,
        softHeaderTint: Color,
        averageLuminance: Double = 0.36
    ) {
        self.topLeading = topLeading
        self.topTrailing = topTrailing
        self.bottomLeading = bottomLeading
        self.bottomTrailing = bottomTrailing
        self.accentTint = accentTint
        self.softHeaderTint = softHeaderTint
        self.averageLuminance = averageLuminance
    }

    static let fallback = ArtworkPalette(
        topLeading: Color(red: 0.16, green: 0.21, blue: 0.30),
        topTrailing: Color(red: 0.24, green: 0.19, blue: 0.24),
        bottomLeading: Color(red: 0.22, green: 0.16, blue: 0.14),
        bottomTrailing: Color(red: 0.11, green: 0.12, blue: 0.15),
        accentTint: Color(red: 0.22, green: 0.24, blue: 0.32),
        softHeaderTint: Color(red: 0.72, green: 0.70, blue: 0.68)
    )

    static func demoPalette(for id: String) -> ArtworkPalette {
        switch id {
        case "demo-1":
            return ArtworkPalette(
                topLeading: Color(red: 0.16, green: 0.25, blue: 0.39),
                topTrailing: Color(red: 0.35, green: 0.23, blue: 0.20),
                bottomLeading: Color(red: 0.18, green: 0.18, blue: 0.26),
                bottomTrailing: Color(red: 0.11, green: 0.13, blue: 0.18),
                accentTint: Color(red: 0.42, green: 0.34, blue: 0.26),
                softHeaderTint: Color(red: 0.46, green: 0.56, blue: 0.72)
            )
        case "demo-2":
            return ArtworkPalette(
                topLeading: Color(red: 0.44, green: 0.29, blue: 0.31),
                topTrailing: Color(red: 0.26, green: 0.20, blue: 0.28),
                bottomLeading: Color(red: 0.24, green: 0.18, blue: 0.20),
                bottomTrailing: Color(red: 0.14, green: 0.12, blue: 0.15),
                accentTint: Color(red: 0.52, green: 0.36, blue: 0.36),
                softHeaderTint: Color(red: 0.78, green: 0.58, blue: 0.60)
            )
        case "demo-3":
            return ArtworkPalette(
                topLeading: Color(red: 0.20, green: 0.34, blue: 0.31),
                topTrailing: Color(red: 0.16, green: 0.24, blue: 0.30),
                bottomLeading: Color(red: 0.14, green: 0.22, blue: 0.22),
                bottomTrailing: Color(red: 0.10, green: 0.14, blue: 0.16),
                accentTint: Color(red: 0.28, green: 0.44, blue: 0.38),
                softHeaderTint: Color(red: 0.48, green: 0.68, blue: 0.62)
            )
        case "demo-4":
            return ArtworkPalette(
                topLeading: Color(red: 0.27, green: 0.25, blue: 0.42),
                topTrailing: Color(red: 0.22, green: 0.20, blue: 0.34),
                bottomLeading: Color(red: 0.16, green: 0.15, blue: 0.24),
                bottomTrailing: Color(red: 0.11, green: 0.11, blue: 0.16),
                accentTint: Color(red: 0.36, green: 0.33, blue: 0.54),
                softHeaderTint: Color(red: 0.58, green: 0.56, blue: 0.78)
            )
        case "demo-5":
            return ArtworkPalette(
                topLeading: Color(red: 0.38, green: 0.34, blue: 0.22),
                topTrailing: Color(red: 0.28, green: 0.22, blue: 0.16),
                bottomLeading: Color(red: 0.22, green: 0.19, blue: 0.14),
                bottomTrailing: Color(red: 0.14, green: 0.12, blue: 0.10),
                accentTint: Color(red: 0.50, green: 0.42, blue: 0.26),
                softHeaderTint: Color(red: 0.76, green: 0.68, blue: 0.48)
            )
        default:
            return ArtworkPalette(
                topLeading: Color(red: 0.25, green: 0.33, blue: 0.39),
                topTrailing: Color(red: 0.18, green: 0.24, blue: 0.30),
                bottomLeading: Color(red: 0.15, green: 0.20, blue: 0.25),
                bottomTrailing: Color(red: 0.10, green: 0.13, blue: 0.17),
                accentTint: Color(red: 0.32, green: 0.42, blue: 0.49),
                softHeaderTint: Color(red: 0.54, green: 0.66, blue: 0.74)
            )
        }
    }

    static func extract(coverID: String?, pipeline: ImagePipeline, http: MusicHTTP) async -> ArtworkPalette {
        guard let coverID, !coverID.isEmpty else { return .fallback }
        if coverID.hasPrefix("demo-") {
            return demoPalette(for: coverID)
        }
        let url: URL? = if coverID.hasPrefix("http://") || coverID.hasPrefix("https://") || coverID.hasPrefix("/") {
            http.absoluteURL(path: coverID)
        } else {
            http.coverURL(coverID, size: 160)
        }
        guard let url else { return .fallback }
        let req = ImageRequest(url: url, processors: [.resize(size: CGSize(width: 64, height: 64), contentMode: .aspectFill)])
        guard let img = try? await pipeline.image(for: req) else { return .fallback }
        return await Task.detached(priority: .utility) {
            ArtworkPalette.extract(from: img)
        }.value
    }

    static func extract(from image: PlatformImage) -> ArtworkPalette {
        guard let cg = image.cgImageCompat else { return .fallback }
        let side = 8
        let bytesPerRow = side * 4
        var raw = [UInt8](repeating: 0, count: side * bytesPerRow)
        let colorSpace = CGColorSpaceCreateDeviceRGB()
        guard let ctx = CGContext(
            data: &raw,
            width: side,
            height: side,
            bitsPerComponent: 8,
            bytesPerRow: bytesPerRow,
            space: colorSpace,
            bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue
        ) else { return .fallback }

        ctx.interpolationQuality = .medium
        ctx.setFillColor(red: 0.14, green: 0.14, blue: 0.15, alpha: 1)
        ctx.fill(CGRect(x: 0, y: 0, width: side, height: side))
        ctx.draw(cg, in: CGRect(x: 0, y: 0, width: side, height: side))

        func averageQuadrant(xRange: Range<Int>, yRange: Range<Int>) -> (r: Double, g: Double, b: Double) {
            var rSum = 0.0, gSum = 0.0, bSum = 0.0, count = 0.0
            for y in yRange {
                for x in xRange {
                    let i = (y * side + x) * 4
                    rSum += Double(raw[i]) / 255.0
                    gSum += Double(raw[i + 1]) / 255.0
                    bSum += Double(raw[i + 2]) / 255.0
                    count += 1
                }
            }
            guard count > 0 else { return (0.18, 0.18, 0.20) }
            return (rSum / count, gSum / count, bSum / count)
        }

        func richColor(_ rgb: (r: Double, g: Double, b: Double), targetMaxBrightness: Double = 0.44) -> Color {
            let hsba = PlatformColor(red: rgb.r, green: rgb.g, blue: rgb.b, alpha: 1).hsbaComponents
            let boostedSat = min(0.82, max(hsba.saturation * 1.28, hsba.saturation > 0.06 ? 0.24 : 0.08))
            let clampedBri = min(CGFloat(targetMaxBrightness), max(0.14, hsba.brightness * 0.72))
            return Color(hue: Double(hsba.hue), saturation: Double(boostedSat), brightness: Double(clampedBri))
        }

        func pastelHeaderColor(_ rgb: (r: Double, g: Double, b: Double)) -> Color {
            let hsba = PlatformColor(red: rgb.r, green: rgb.g, blue: rgb.b, alpha: 1).hsbaComponents
            let softSat = min(0.46, max(hsba.saturation * 0.85, hsba.saturation > 0.05 ? 0.16 : 0.04))
            let airyBri = min(0.84, max(0.56, hsba.brightness * 0.92 + 0.18))
            return Color(hue: Double(hsba.hue), saturation: Double(softSat), brightness: Double(airyBri))
        }

        let q1 = averageQuadrant(xRange: 0..<4, yRange: 0..<4)
        let q2 = averageQuadrant(xRange: 4..<8, yRange: 0..<4)
        let q3 = averageQuadrant(xRange: 0..<4, yRange: 4..<8)
        let q4 = averageQuadrant(xRange: 4..<8, yRange: 4..<8)
        let center = averageQuadrant(xRange: 2..<6, yRange: 2..<6)
        let allAvg = averageQuadrant(xRange: 0..<8, yRange: 0..<8)
        let avgLum = min(1.0, max(0.0, 0.2126 * allAvg.r + 0.7152 * allAvg.g + 0.0722 * allAvg.b))

        return ArtworkPalette(
            topLeading: richColor(q1, targetMaxBrightness: 0.48),
            topTrailing: richColor(q2, targetMaxBrightness: 0.42),
            bottomLeading: richColor(q3, targetMaxBrightness: 0.36),
            bottomTrailing: richColor(q4, targetMaxBrightness: 0.30),
            accentTint: richColor(center, targetMaxBrightness: 0.50),
            softHeaderTint: pastelHeaderColor(center),
            averageLuminance: avgLum
        )
    }

    var meshColors: [Color] {
        [
            topLeading, topTrailing, bottomTrailing,
            accentTint, topLeading.opacity(0.92), bottomLeading,
            bottomLeading, bottomTrailing, Color(red: 0.07, green: 0.07, blue: 0.08)
        ]
    }
}

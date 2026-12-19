import CoreImage
import Foundation
import SwiftUI

#if canImport(UIKit)
import UIKit
#elseif canImport(AppKit)
import AppKit
#endif

/// Cross-platform memory bridge unifying Nuke's per-size resized `CoverView` images with
/// `MusicPlayer.cachedCoverSync` so track transitions never flash black or fall back to gray.
final class CoverCacheBridge: @unchecked Sendable {
    static let shared = CoverCacheBridge()

    private final class Entry: NSObject {
        let image: PlatformImage
        let pixelWidth: Int
        let pixelArea: Int

        init(image: PlatformImage) {
            self.image = image
            if let cg = image.cgImageCompat {
                self.pixelWidth = cg.width
                self.pixelArea = cg.width * cg.height
            } else {
                let w = Int(max(1, image.size.width))
                let h = Int(max(1, image.size.height))
                self.pixelWidth = w
                self.pixelArea = w * h
            }
        }
    }

    private let cache: NSCache<NSString, Entry> = {
        let c = NSCache<NSString, Entry>()
        c.countLimit = 220
        return c
    }()
    private let lock = NSLock()

    func store(_ image: PlatformImage, for coverID: String) {
        guard !coverID.isEmpty else { return }
        let key = coverID as NSString
        let candidate = Entry(image: image)
        lock.lock()
        defer { lock.unlock() }
        if let existing = cache.object(forKey: key), existing.pixelArea > candidate.pixelArea {
            return
        }
        cache.setObject(candidate, forKey: key)
    }

    func image(for coverID: String) -> PlatformImage? {
        guard !coverID.isEmpty else { return nil }
        lock.lock()
        let hit = cache.object(forKey: coverID as NSString)?.image
        lock.unlock()
        return hit
    }

    func clear() {
        lock.lock()
        cache.removeAllObjects()
        lock.unlock()
    }

    static func isHighResolution(_ image: PlatformImage) -> Bool {
        if let cg = image.cgImageCompat {
            return max(cg.width, cg.height) >= 400
        }
        return max(image.size.width, image.size.height) >= 400
    }
}

/// Pre-bakes a 192x192 softened artwork texture once off the main thread so neither iOS nor macOS
/// pays full-screen real-time Gaussian blur GPU bandwidth every frame.
enum AmbientBackdropRenderer {
    private static let context = CIContext(options: [.useSoftwareRenderer: false])
    private static let textureCache: NSCache<NSNumber, CGImage> = {
        let c = NSCache<NSNumber, CGImage>()
        c.countLimit = 12
        return c
    }()

    nonisolated static func render(_ image: CGImage, cacheKey: Int? = nil) -> CGImage? {
        if let cacheKey, let cached = textureCache.object(forKey: NSNumber(value: cacheKey)) {
            return cached
        }
        let side: CGFloat = 192
        let minDim = CGFloat(max(1, min(image.width, image.height)))
        let scale = side / minDim
        let source = CIImage(cgImage: image).transformed(by: .init(scaleX: scale, y: scale))
        let crop = CGRect(
            x: source.extent.midX - side / 2,
            y: source.extent.midY - side / 2,
            width: side,
            height: side
        )
        let softened = source.clampedToExtent().applyingGaussianBlur(sigma: side * 0.05)
        guard let output = context.createCGImage(softened, from: crop) else { return nil }
        if let cacheKey {
            textureCache.setObject(output, forKey: NSNumber(value: cacheKey))
        }
        return output
    }
}

/// Unified flowing ambient cover backdrop shared across iOS & macOS Now Playing and Song Art views.
/// - Pre-bakes a 192x192 soft texture off the main thread (zero live full-screen radius-68 blur).
/// - Keeps the previous texture during brief track-switch fetches so artwork changes crossfade without flashing gray.
struct AmbientCoverBackdrop: View {
    let artwork: PlatformImage?
    let palette: ArtworkPalette
    var moving: Bool = false
    var showArtwork: Bool = true
    var saturation: Double = 0.88
    var dimTop: Double = 0.20
    var dimMiddle: Double = 0.28
    var dimBottom: Double = 0.44
    var preservePreviousOnNil: Bool = true

    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @Environment(\.accessibilityReduceTransparency) private var reduceTransparency
    @State private var elapsed: TimeInterval = 0
    @State private var started: Date?
    @State private var texture: PlatformImage?

    private var effectiveMoving: Bool { moving && !reduceMotion }
    private var effectiveShowArtwork: Bool { showArtwork && !reduceTransparency }

    var body: some View {
        GeometryReader { geo in
            let side = max(1, max(geo.size.width, geo.size.height))
            let cover = effectiveShowArtwork ? texture : nil
            // 慢速环境流光周期 15~20 秒，12fps + Metal 单层光栅化视觉完全顺滑且大幅降低 GPU/CPU 占用。
            TimelineView(.animation(minimumInterval: 1.0 / 12, paused: !effectiveMoving)) { clock in
                let t = elapsed + (started.map { clock.date.timeIntervalSince($0) } ?? 0)
                let light = UnitPoint(x: 0.50 + 0.44 * sin(t * 0.43), y: 0.48 + 0.40 * cos(t * 0.57))
                let shade = UnitPoint(x: 0.50 - 0.45 * cos(t * 0.51), y: 0.50 - 0.43 * sin(t * 0.39))
                ZStack {
                    Color(red: 17 / 255, green: 17 / 255, blue: 16 / 255)
                    if !reduceTransparency {
                        LinearGradient(
                            colors: [palette.topLeading, palette.bottomTrailing],
                            startPoint: .topLeading,
                            endPoint: .bottomTrailing
                        )
                        if let cover {
                            platformImageView(cover)
                                .resizable()
                                .scaledToFill()
                                .frame(width: side * 1.45, height: side * 1.45)
                                .saturation(saturation)
                                .offset(
                                    x: effectiveMoving ? side * 0.095 * sin(t * 0.31) : 0,
                                    y: effectiveMoving ? side * 0.085 * sin(t * 0.43) : 0
                                )
                                .id(ObjectIdentifier(cover))
                                .transition(.opacity)
                        }
                        wash(
                            palette.softHeaderTint.opacity(cover == nil ? 0.72 : 0.28),
                            center: light,
                            radius: side * (0.49 + 0.08 * sin(t * 0.54))
                        )
                        wash(
                            palette.bottomLeading.opacity(cover == nil ? 1.0 : 0.34),
                            center: shade,
                            radius: side * 0.53
                        )
                        let brightGuard = Self.adaptiveBrightDimBoost(for: palette.averageLuminance)
                        LinearGradient(
                            colors: [
                                Color.black.opacity(min(0.76, dimTop + brightGuard)),
                                Color.black.opacity(min(0.78, dimMiddle + brightGuard)),
                                Color.black.opacity(min(0.84, dimBottom + brightGuard * 0.85))
                            ],
                            startPoint: .top,
                            endPoint: .bottom
                        )
                    }
                }
                .frame(width: geo.size.width, height: geo.size.height)
                .clipped()
                .drawingGroup(opaque: true)
                .animation(reduceMotion ? nil : .easeInOut(duration: 0.75), value: palette)
                .animation(reduceMotion ? nil : .easeInOut(duration: 0.65), value: cover.map(ObjectIdentifier.init))
            }
        }
        .ignoresSafeArea()
        .allowsHitTesting(false)
        .task(id: effectiveShowArtwork ? artwork.map(ObjectIdentifier.init) : nil) {
            guard effectiveShowArtwork else {
                texture = nil
                return
            }
            guard let artwork else {
                if !preservePreviousOnNil {
                    texture = nil
                }
                return
            }
            guard let cg = artwork.cgImageCompat else { return }
            let cacheKey = ObjectIdentifier(artwork).hashValue
            let blurred = await Task.detached(priority: .utility) {
                AmbientBackdropRenderer.render(cg, cacheKey: cacheKey)
            }.value
            guard !Task.isCancelled, let blurred else { return }
            #if canImport(UIKit)
            texture = UIImage(cgImage: blurred)
            #elseif canImport(AppKit)
            texture = NSImage(cgImage: blurred, size: .zero)
            #endif
        }
        .onChange(of: effectiveMoving, initial: true) { _, play in
            let now = Date()
            if let started { elapsed += now.timeIntervalSince(started) }
            started = play ? now : nil
        }
    }

    /// Extra contrast protection when source cover art is high-key (e.g. bright white ACG covers),
    /// ensuring white synchronized lyrics and track metadata stay razor-sharp without muddying dark covers.
    static func adaptiveBrightDimBoost(for averageLuminance: Double) -> Double {
        let excess = max(0.0, averageLuminance - 0.48)
        return min(0.30, excess * 0.62)
    }

    private func platformImageView(_ image: PlatformImage) -> Image {
        #if canImport(UIKit)
        Image(uiImage: image)
        #elseif canImport(AppKit)
        Image(nsImage: image)
        #endif
    }

    private func wash(_ color: Color, center: UnitPoint, radius: CGFloat) -> some View {
        RadialGradient(
            colors: [color, color.opacity(0.54), color.opacity(0)],
            center: center,
            startRadius: 0,
            endRadius: radius
        )
    }
}

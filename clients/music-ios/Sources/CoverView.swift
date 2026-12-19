import Nuke
import NukeUI
import SwiftUI

enum YinqiTheme {
    static let ink = Color(red: 28 / 255, green: 27 / 255, blue: 25 / 255)
    static let warmWhite = Color(red: 249 / 255, green: 247 / 255, blue: 243 / 255)

    /// Clean warm paper (#F6F4F0) in light mode, warm obsidian (#111110) in dark mode.
    static let canvas = Color.yinqiDynamic(
        light: PlatformColor(red: 246 / 255, green: 244 / 255, blue: 240 / 255, alpha: 1),
        dark: PlatformColor(red: 17 / 255, green: 17 / 255, blue: 16 / 255, alpha: 1)
    )
    static let surfaceSubtle = Color.yinqiDynamic(
        light: PlatformColor(red: 237 / 255, green: 234 / 255, blue: 228 / 255, alpha: 1),
        dark: PlatformColor.white.withAlphaComponent(0.07)
    )
    static let surfaceElevated = Color.yinqiDynamic(
        light: PlatformColor(red: 252 / 255, green: 251 / 255, blue: 249 / 255, alpha: 1),
        dark: PlatformColor(red: 0.115, green: 0.112, blue: 0.106, alpha: 1)
    )
    static let hairline = Color.yinqiDynamic(
        light: PlatformColor(red: 28 / 255, green: 27 / 255, blue: 25 / 255, alpha: 0.09),
        dark: PlatformColor.white.withAlphaComponent(0.10)
    )
    static let primary = Color.yinqiDynamic(
        light: PlatformColor(ink),
        dark: PlatformColor(warmWhite)
    )
    static let toggleTrack = Color.yinqiDynamic(
        light: PlatformColor(ink),
        dark: PlatformColor(red: 121 / 255, green: 117 / 255, blue: 110 / 255, alpha: 1)
    )
    static let secondary = Color.yinqiDynamic(
        light: PlatformColor(red: 111 / 255, green: 106 / 255, blue: 98 / 255, alpha: 1),
        dark: PlatformColor.white.withAlphaComponent(0.60)
    )
    static let tertiary = Color.yinqiDynamic(
        light: PlatformColor(red: 122 / 255, green: 116 / 255, blue: 108 / 255, alpha: 1),
        dark: PlatformColor.white.withAlphaComponent(0.36)
    )
    /// Single restrained accent color: warm amber (high-contrast deeper amber on white, luminous on dark).
    /// Amber for always-dark surfaces (player, song art), matching the dark-mode `amber`.
    static let amberOnDark = Color(red: 232 / 255, green: 168 / 255, blue: 73 / 255)
    static let amber = Color.yinqiDynamic(
        light: PlatformColor(red: 181 / 255, green: 104 / 255, blue: 8 / 255, alpha: 1),
        dark: PlatformColor(red: 232 / 255, green: 168 / 255, blue: 73 / 255, alpha: 1)
    )
    /// High-contrast foreground text/icon color rendered on top of `YinqiTheme.amber` pills/badges.
    static let onAmber = Color.yinqiDynamic(
        light: .white,
        dark: PlatformColor(red: 17 / 255, green: 17 / 255, blue: 16 / 255, alpha: 1)
    )
    static let primaryButtonBg = primary
    static let primaryButtonFg = Color.yinqiDynamic(
        light: .white,
        dark: PlatformColor(red: 17 / 255, green: 17 / 255, blue: 16 / 255, alpha: 1)
    )
    static let coverShadow = Color.yinqiDynamic(
        light: PlatformColor.black.withAlphaComponent(0.11),
        dark: PlatformColor.black.withAlphaComponent(0.35)
    )
    static let coverRim = Color.yinqiDynamic(
        light: PlatformColor.black.withAlphaComponent(0.08),
        dark: PlatformColor.white.withAlphaComponent(0.10)
    )
    /// Apple Music-style soft tinted surface for Play / Shuffle secondary action buttons (warm paper harmony).
    static let buttonSoft = Color.yinqiDynamic(
        light: PlatformColor(red: 235 / 255, green: 232 / 255, blue: 225 / 255, alpha: 1), // #EBE8E1
        dark: PlatformColor.white.withAlphaComponent(0.11)
    )
}

enum MusicPalette {
    static let background = YinqiTheme.canvas
    static let secondary = YinqiTheme.secondary
}

struct CoverView: View {
    let coverID: String?
    let pipeline: ImagePipeline
    let http: MusicHTTP
    var size: CGFloat = 64
    var cornerRadius: CGFloat = 8
    var requestPixelSize: Int = 320

    var body: some View {
        Group {
            if let coverID, coverID.hasPrefix("demo-") {
                demoArtwork(for: coverID)
            } else if let coverID, !coverID.isEmpty {
                let url: URL? = if coverID.hasPrefix("http://") || coverID.hasPrefix("https://") || coverID.hasPrefix("/") {
                    http.absoluteURL(path: coverID)
                } else {
                    http.coverURL(coverID, size: requestPixelSize)
                }
                if let url {
                    #if os(macOS)
                    let resizeSide = max(96, ceil(size * 2 / 32) * 32)
                    #else
                    let resizeSide = max(96, ceil(size * 3 / 32) * 32)
                    #endif
                    let request = ImageRequest(
                        url: url,
                        processors: [.resize(size: CGSize(width: resizeSide, height: resizeSide), contentMode: .aspectFill)]
                    )
                    LazyImage(request: request) { state in
                        if let image = state.image {
                            image
                                .resizable()
                                .scaledToFill()
                        } else if let cached = CoverCacheBridge.shared.image(for: coverID) {
                            #if canImport(UIKit)
                            Image(uiImage: cached)
                                .resizable()
                                .scaledToFill()
                            #elseif canImport(AppKit)
                            Image(nsImage: cached)
                                .resizable()
                                .scaledToFill()
                            #endif
                        } else {
                            placeholder
                        }
                    }
                    .onCompletion { result in
                        if case .success(let response) = result {
                            CoverCacheBridge.shared.store(response.image, for: coverID)
                        }
                    }
                    .pipeline(pipeline)
                } else {
                    placeholder
                }
            } else {
                placeholder
            }
        }
        .frame(width: size, height: size)
        .modifier(CoverShapeModifier(size: size, cornerRadius: cornerRadius))
        .accessibilityHidden(true)
    }

    private var placeholder: some View {
        YinqiTheme.surfaceSubtle.overlay {
            Image(systemName: "music.note")
                .font(.system(size: max(13, size * 0.28), weight: .light))
                .foregroundStyle(YinqiTheme.tertiary)
        }
    }

    private func demoArtwork(for id: String) -> some View {
        let palettes: [String: (Color, Color, Color)] = [
            "demo-1": (Color(red: 0.16, green: 0.25, blue: 0.39), Color(red: 0.35, green: 0.23, blue: 0.20), Color(red: 0.90, green: 0.83, blue: 0.68)),
            "demo-2": (Color(red: 0.44, green: 0.29, blue: 0.31), Color(red: 0.18, green: 0.17, blue: 0.22), Color(red: 0.88, green: 0.72, blue: 0.66)),
            "demo-3": (Color(red: 0.20, green: 0.34, blue: 0.31), Color(red: 0.13, green: 0.18, blue: 0.24), Color(red: 0.76, green: 0.85, blue: 0.72)),
            "demo-4": (Color(red: 0.27, green: 0.25, blue: 0.42), Color(red: 0.14, green: 0.14, blue: 0.20), Color(red: 0.78, green: 0.76, blue: 0.90)),
            "demo-5": (Color(red: 0.38, green: 0.34, blue: 0.22), Color(red: 0.17, green: 0.15, blue: 0.13), Color(red: 0.92, green: 0.80, blue: 0.56)),
            "demo-6": (Color(red: 0.25, green: 0.33, blue: 0.39), Color(red: 0.14, green: 0.18, blue: 0.22), Color(red: 0.75, green: 0.84, blue: 0.89))
        ]
        let p = palettes[id] ?? palettes["demo-1"]!
        return ZStack {
            LinearGradient(colors: [p.0, p.1], startPoint: .topLeading, endPoint: .bottomTrailing)
            Circle()
                .fill(p.2.opacity(0.88))
                .frame(width: size * 0.32, height: size * 0.32)
                .offset(x: size * 0.17, y: -size * 0.15)
                .blur(radius: size > 120 ? 1.5 : 0.4)
        }
    }
}

/// 无 GeometryReader 的自适应正方形封面：彻底消除网格滚动时的每格布局测量抖动。
struct FlexibleCoverView: View {
    let coverID: String?
    let pipeline: ImagePipeline
    let http: MusicHTTP
    var cornerRadius: CGFloat = 10
    var requestPixelSize: Int = 360

    var body: some View {
        Color.clear
            .aspectRatio(1, contentMode: .fit)
            .overlay {
                if let coverID, coverID.hasPrefix("demo-") {
                    CoverView(
                        coverID: coverID,
                        pipeline: pipeline,
                        http: http,
                        size: 200,
                        cornerRadius: 0,
                        requestPixelSize: requestPixelSize
                    )
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
                } else if let coverID, !coverID.isEmpty, let url = resolvedURL(for: coverID) {
                    let request = ImageRequest(
                        url: url,
                        processors: [.resize(size: CGSize(width: requestPixelSize, height: requestPixelSize), contentMode: .aspectFill)]
                    )
                    LazyImage(request: request) { state in
                        if let image = state.image {
                            image
                                .resizable()
                                .scaledToFill()
                        } else if let cached = CoverCacheBridge.shared.image(for: coverID) {
                            #if canImport(UIKit)
                            Image(uiImage: cached)
                                .resizable()
                                .scaledToFill()
                            #elseif canImport(AppKit)
                            Image(nsImage: cached)
                                .resizable()
                                .scaledToFill()
                            #endif
                        } else {
                            placeholder
                        }
                    }
                    .onCompletion { result in
                        if case .success(let response) = result {
                            CoverCacheBridge.shared.store(response.image, for: coverID)
                        }
                    }
                    .pipeline(pipeline)
                } else {
                    placeholder
                }
            }
            .clipShape(.rect(cornerRadius: cornerRadius, style: .continuous))
            .overlay {
                if cornerRadius > 0 {
                    RoundedRectangle(cornerRadius: cornerRadius, style: .continuous)
                        .strokeBorder(YinqiTheme.coverRim, lineWidth: 0.5)
                }
            }
            .accessibilityHidden(true)
    }

    private func resolvedURL(for coverID: String) -> URL? {
        if coverID.hasPrefix("http://") || coverID.hasPrefix("https://") || coverID.hasPrefix("/") {
            return http.absoluteURL(path: coverID)
        }
        return http.coverURL(coverID, size: requestPixelSize)
    }

    private var placeholder: some View {
        YinqiTheme.surfaceSubtle.overlay {
            Image(systemName: "music.note")
                .font(.system(size: 24, weight: .light))
                .foregroundStyle(YinqiTheme.tertiary)
        }
    }
}

private struct CoverShapeModifier: ViewModifier {
    let size: CGFloat
    let cornerRadius: CGFloat

    private var isCircle: Bool { size > 0 && cornerRadius >= size / 2 }

    func body(content: Content) -> some View {
        if isCircle {
            content
                .clipShape(Circle())
                .overlay {
                    Circle().strokeBorder(YinqiTheme.coverRim, lineWidth: 0.5)
                }
        } else {
            content
                .clipShape(.rect(cornerRadius: cornerRadius, style: .continuous))
                .overlay {
                    if cornerRadius > 0 {
                        RoundedRectangle(cornerRadius: cornerRadius, style: .continuous)
                            .strokeBorder(YinqiTheme.coverRim, lineWidth: 0.5)
                    }
                }
        }
    }
}

func formatDuration(_ seconds: Double) -> String {
    guard seconds.isFinite && seconds > 0 else { return "0:00" }
    let total = Int(min(seconds, Double(Int32.max)))
    return String(format: "%d:%02d", total / 60, total % 60)
}

func formatBytes(_ bytes: Int64) -> String {
    let clamped = max(0, bytes)
    if clamped == 0 { return "0 MB" }
    let mb = Double(clamped) / 1_048_576.0
    if mb >= 1024 {
        return String(format: "%.2f GB", mb / 1024.0)
    }
    if mb >= 1 {
        return String(format: mb >= 100 ? "%.0f MB" : "%.1f MB", mb)
    }
    let kb = max(1, clamped / 1024)
    return "\(kb) KB"
}

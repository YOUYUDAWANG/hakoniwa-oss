import CoreGraphics
import Foundation
import SwiftUI

#if canImport(UIKit)
import UIKit

typealias PlatformImage = UIImage
typealias PlatformColor = UIColor
typealias PlatformFont = UIFont
#elseif canImport(AppKit)
import AppKit

typealias PlatformImage = NSImage
typealias PlatformColor = NSColor
typealias PlatformFont = NSFont
#endif

extension PlatformImage {
    var cgImageCompat: CGImage? {
        #if canImport(UIKit)
        cgImage
        #elseif canImport(AppKit)
        cgImage(forProposedRect: nil, context: nil, hints: nil)
        #endif
    }

    func pngDataCompat() -> Data? {
        #if canImport(UIKit)
        pngData()
        #elseif canImport(AppKit)
        guard let cg = cgImageCompat else { return nil }
        let rep = NSBitmapImageRep(cgImage: cg)
        return rep.representation(using: .png, properties: [:])
        #endif
    }

    static func fromFilePath(_ path: String) -> PlatformImage? {
        #if canImport(UIKit)
        UIImage(contentsOfFile: path)
        #elseif canImport(AppKit)
        NSImage(contentsOfFile: path)
        #endif
    }
}

extension PlatformColor {
    var hsbaComponents: (hue: CGFloat, saturation: CGFloat, brightness: CGFloat, alpha: CGFloat) {
        var h: CGFloat = 0
        var s: CGFloat = 0
        var b: CGFloat = 0
        var a: CGFloat = 0
        #if canImport(UIKit)
        getHue(&h, saturation: &s, brightness: &b, alpha: &a)
        #elseif canImport(AppKit)
        let rgb = usingColorSpace(.sRGB) ?? self
        rgb.getHue(&h, saturation: &s, brightness: &b, alpha: &a)
        #endif
        return (h, s, b, a)
    }

    static var platformCanvasBackground: PlatformColor {
        // Warm paper (#F6F4F0) in light mode across both iOS and macOS — never cold gray or harsh pure white.
        PlatformColor(red: 246 / 255, green: 244 / 255, blue: 240 / 255, alpha: 1)
    }
}

extension Color {
    static func yinqiDynamic(light: PlatformColor, dark: PlatformColor) -> Color {
        #if canImport(UIKit)
        Color(uiColor: UIColor { trait in
            trait.userInterfaceStyle == .dark ? dark : light
        })
        #elseif canImport(AppKit)
        Color(nsColor: NSColor(name: nil) { appearance in
            appearance.bestMatch(from: [.darkAqua, .aqua]) == .darkAqua ? dark : light
        })
        #endif
    }
}

enum PlatformDevice {
    #if canImport(AppKit)
    /// Instant, cached local device name — avoids synchronous `Host.current()` mDNS lookups on `@MainActor`.
    private static let cachedMacHostName: String = {
        let raw = ProcessInfo.processInfo.hostName
            .replacingOccurrences(of: ".local", with: "", options: [.anchored, .backwards, .caseInsensitive])
            .trimmingCharacters(in: .whitespacesAndNewlines)
        return raw.isEmpty ? "Mac" : raw
    }()
    #endif

    @MainActor
    static var handoffModelName: String {
        #if canImport(UIKit)
        UIDevice.current.model
        #elseif canImport(AppKit)
        cachedMacHostName
        #endif
    }
}

enum PlatformGraphics {
    static func renderImage(size: CGSize, draw: (CGContext) -> Void) -> PlatformImage {
        let width = max(1, Int(size.width.rounded()))
        let height = max(1, Int(size.height.rounded()))
        let colorSpace = CGColorSpaceCreateDeviceRGB()
        guard let ctx = CGContext(
            data: nil,
            width: width,
            height: height,
            bitsPerComponent: 8,
            bytesPerRow: width * 4,
            space: colorSpace,
            bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue
        ) else {
            return PlatformImage()
        }
        // Normalize to top-left origin so drawing coordinates match UIKit across iOS & macOS.
        ctx.translateBy(x: 0, y: CGFloat(height))
        ctx.scaleBy(x: 1, y: -1)
        draw(ctx)
        guard let cg = ctx.makeImage() else { return PlatformImage() }
        #if canImport(UIKit)
        return UIImage(cgImage: cg)
        #elseif canImport(AppKit)
        return NSImage(cgImage: cg, size: size)
        #endif
    }
}

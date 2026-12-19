import CoreGraphics
#if os(macOS)
import AppKit
typealias ShuxiImage = NSImage

extension NSImage {
    var shuxiCGImage: CGImage? {
        cgImage(forProposedRect: nil, context: nil, hints: nil)
    }

    static func fromCGImage(_ cg: CGImage) -> NSImage {
        NSImage(cgImage: cg, size: NSSize(width: cg.width, height: cg.height))
    }

    func shuxiCropped(to cg: CGImage) -> NSImage {
        NSImage(cgImage: cg, size: NSSize(width: cg.width, height: cg.height))
    }

    var shuxiEstimatedMemoryCost: Int {
        if let cg = shuxiCGImage {
            return max(1, cg.width * cg.height * 4)
        }
        return max(1, Int(size.width * size.height * 4))
    }
}
#else
import UIKit
typealias ShuxiImage = UIImage

extension UIImage {
    var shuxiCGImage: CGImage? { cgImage }

    static func fromCGImage(_ cg: CGImage) -> UIImage {
        UIImage(cgImage: cg)
    }

    func shuxiCropped(to cg: CGImage) -> UIImage {
        UIImage(cgImage: cg, scale: scale, orientation: imageOrientation)
    }

    var shuxiEstimatedMemoryCost: Int {
        max(1, Int(size.width * size.height * scale * scale * 4))
    }
}
#endif

import ImageIO
import SwiftUI
#if os(macOS)
import AppKit
#else
import UIKit
#endif

// MARK: - 按屏降采样解码（防高清单行本 OOM）

enum ComicDownsampler {
    static func decode(data: Data, maxPixelDimension: CGFloat) -> ShuxiImage? {
        guard !data.isEmpty else { return nil }
        let srcOpts = [kCGImageSourceShouldCache: false] as CFDictionary
        guard let source = CGImageSourceCreateWithData(data as CFData, srcOpts) else {
            return ShuxiImage(data: data)
        }
        let targetMax = max(128, round(maxPixelDimension))
        let thumbOpts: [CFString: Any] = [
            kCGImageSourceCreateThumbnailFromImageAlways: true,
            kCGImageSourceShouldCacheImmediately: true,
            kCGImageSourceCreateThumbnailWithTransform: true,
            kCGImageSourceThumbnailMaxPixelSize: targetMax,
        ]
        if let cg = CGImageSourceCreateThumbnailAtIndex(source, 0, thumbOpts as CFDictionary) {
            return ShuxiImage.fromCGImage(cg)
        }
        if let full = CGImageSourceCreateImageAtIndex(source, 0, nil) {
            return ShuxiImage.fromCGImage(full)
        }
        return ShuxiImage(data: data)
    }

    static func decodeThumbnail(data: Data) -> ShuxiImage? {
        decode(data: data, maxPixelDimension: 180)
    }
}

// MARK: - 自动裁切漫画白边/黑边（改编自 Aidoku CropBordersProcessor）

enum ComicBorderCropper {
    private static let whiteThreshold = 0xAA
    private static let blackThreshold = 0x05
    private static let downscale: CGFloat = 0.4

    static func crop(_ image: ShuxiImage) -> ShuxiImage {
        guard let cgImage = image.shuxiCGImage, cgImage.width >= 40, cgImage.height >= 40 else { return image }
        return autoreleasepool {
            let smallW = max(16, Int((CGFloat(cgImage.width) * downscale).rounded()))
            let smallH = max(16, Int((CGFloat(cgImage.height) * downscale).rounded()))
            var pixels = [UInt8](repeating: 0, count: smallW * smallH * 4)
            let space = CGColorSpaceCreateDeviceRGB()
            let ok = pixels.withUnsafeMutableBytes { buf -> Bool in
                guard let ctx = CGContext(
                    data: buf.baseAddress,
                    width: smallW,
                    height: smallH,
                    bitsPerComponent: 8,
                    bytesPerRow: smallW * 4,
                    space: space,
                    bitmapInfo: CGImageAlphaInfo.premultipliedFirst.rawValue
                ) else { return false }
                ctx.interpolationQuality = .low
                ctx.draw(cgImage, in: CGRect(x: 0, y: 0, width: smallW, height: smallH))
                return true
            }
            guard ok else { return image }

            var perimeterWhite = 0, perimeterBlack = 0, perimeterCount = 0
            for x in 0..<smallW {
                for y in [0, smallH - 1] {
                    let idx = (y * smallW + x) * 4
                    if pixels[idx] == 0 { continue }
                    let r = Int(pixels[idx + 1]), g = Int(pixels[idx + 2]), b = Int(pixels[idx + 3])
                    perimeterCount += 1
                    if r > whiteThreshold && g > whiteThreshold && b > whiteThreshold { perimeterWhite += 1 }
                    else if r < blackThreshold && g < blackThreshold && b < blackThreshold { perimeterBlack += 1 }
                }
            }
            for y in 0..<smallH {
                for x in [0, smallW - 1] {
                    let idx = (y * smallW + x) * 4
                    if pixels[idx] == 0 { continue }
                    let r = Int(pixels[idx + 1]), g = Int(pixels[idx + 2]), b = Int(pixels[idx + 3])
                    perimeterCount += 1
                    if r > whiteThreshold && g > whiteThreshold && b > whiteThreshold { perimeterWhite += 1 }
                    else if r < blackThreshold && g < blackThreshold && b < blackThreshold { perimeterBlack += 1 }
                }
            }
            let stripWhite = perimeterCount > 0 && Double(perimeterWhite) / Double(perimeterCount) >= 0.45
            let stripBlack = perimeterCount > 0 && Double(perimeterBlack) / Double(perimeterCount) >= 0.45
            guard stripWhite || stripBlack else { return image }

            var lowX = smallW
            var lowY = smallH
            var highX = 0
            var highY = 0
            for y in 0..<smallH {
                for x in 0..<smallW {
                    let idx = (y * smallW + x) * 4
                    let a = pixels[idx]
                    if a == 0 { continue }
                    let r = Int(pixels[idx + 1]), g = Int(pixels[idx + 2]), b = Int(pixels[idx + 3])
                    if stripWhite && r > whiteThreshold && g > whiteThreshold && b > whiteThreshold { continue }
                    if stripBlack && r < blackThreshold && g < blackThreshold && b < blackThreshold { continue }
                    if x < lowX { lowX = x }
                    if x > highX { highX = x }
                    if y < lowY { lowY = y }
                    if y > highY { highY = y }
                }
            }

            guard lowX < highX, lowY < highY else { return image }
            let scaleX = CGFloat(cgImage.width) / CGFloat(smallW)
            let scaleY = CGFloat(cgImage.height) / CGFloat(smallH)
            let cropRect = CGRect(
                x: floor(CGFloat(lowX) * scaleX),
                y: floor(CGFloat(lowY) * scaleY),
                width: ceil(CGFloat(highX - lowX + 1) * scaleX),
                height: ceil(CGFloat(highY - lowY + 1) * scaleY)
            ).intersection(CGRect(x: 0, y: 0, width: cgImage.width, height: cgImage.height))

            let areaRatio = (cropRect.width * cropRect.height) / CGFloat(cgImage.width * cgImage.height)
            guard !cropRect.isEmpty, areaRatio >= 0.35, areaRatio < 0.985,
                  let cropped = cgImage.cropping(to: cropRect) else {
                return image
            }
            return image.shuxiCropped(to: cropped)
        }
    }
}

// MARK: - 页边智能取色/上下渐变背景（改编自 Aidoku PageBackground，规范化 RGBA 采样防灰度越界）

enum ComicPageBackground: Equatable {
    case solid(Color)
    case verticalGradient([Color])

    static let defaultDark = Color(red: 0.071, green: 0.067, blue: 0.063)

    var isLightEdge: Bool {
        let color: Color
        switch self {
        case .solid(let c): color = c
        case .verticalGradient(let arr): color = arr.first ?? ComicPageBackground.defaultDark
        }
        var r: CGFloat = 0, g: CGFloat = 0, b: CGFloat = 0, a: CGFloat = 0
        #if os(macOS)
        guard let converted = NSColor(color).usingColorSpace(.sRGB) else { return false }
        converted.getRed(&r, green: &g, blue: &b, alpha: &a)
        #else
        guard UIColor(color).getRed(&r, green: &g, blue: &b, alpha: &a) else { return false }
        #endif
        return (0.2126 * r + 0.7152 * g + 0.0722 * b) > 0.65
    }

    static func choose(for image: ShuxiImage, isLandscape: Bool) -> ComicPageBackground {
        guard let cgImage = image.shuxiCGImage, cgImage.width >= 50, cgImage.height >= 50 else {
            return .solid(defaultDark)
        }
        // 先归一化绘制到固定小尺寸 8-bit RGBA，兼顾 PNG/WebP/灰度扫描版与内存安全。
        let w = min(cgImage.width, 320)
        let h = max(50, Int(round(CGFloat(w) * CGFloat(cgImage.height) / CGFloat(cgImage.width))))
        var pixels = [UInt8](repeating: 255, count: w * h * 4)
        let space = CGColorSpaceCreateDeviceRGB()
        let ok = pixels.withUnsafeMutableBytes { buf -> Bool in
            guard let ctx = CGContext(
                data: buf.baseAddress,
                width: w,
                height: h,
                bitsPerComponent: 8,
                bytesPerRow: w * 4,
                space: space,
                bitmapInfo: CGBitmapInfo.byteOrder32Big.rawValue | CGImageAlphaInfo.premultipliedLast.rawValue
            ) else { return false }
            ctx.draw(cgImage, in: CGRect(x: 0, y: 0, width: w, height: h))
            return true
        }
        guard ok else { return .solid(defaultDark) }

        struct Pixel {
            let r: Int, g: Int, b: Int, a: Int
            var isDark: Bool { r < 40 && g < 40 && b < 40 && a > 200 }
            var isWhite: Bool { r + g + b > 740 }
            func isClose(to o: Pixel) -> Bool { abs(r - o.r) < 30 && abs(g - o.g) < 30 && abs(b - o.b) < 30 }
            var swiftColor: Color { Color(red: Double(r) / 255, green: Double(g) / 255, blue: Double(b) / 255) }
        }

        @inline(__always)
        func pixelAt(x: Int, y: Int) -> Pixel {
            let cx = max(0, min(w - 1, x))
            let cy = max(0, min(h - 1, y))
            let off = (cy * w + cx) * 4
            return Pixel(r: Int(pixels[off]), g: Int(pixels[off + 1]), b: Int(pixels[off + 2]), a: Int(pixels[off + 3]))
        }

        let top = 3
        let bot = h - 4
        let left = max(1, Int(Double(w) * 0.0275))
        let right = max(left + 1, w - 1 - left)
        let midX = w / 2
        let midY = h / 2

        let tl = pixelAt(x: left, y: top)
        let tc = pixelAt(x: midX, y: top)
        let tr = pixelAt(x: right, y: top)
        let ml = pixelAt(x: left, y: midY)
        let mr = pixelAt(x: right, y: midY)
        let bl = pixelAt(x: left, y: bot)
        let bc = pixelAt(x: midX, y: bot)
        let br = pixelAt(x: right, y: bot)

        var darkScore = 0
        var whiteScore = 0
        for p in [tl, tc, tr, ml, mr, bl, bc, br] {
            if p.isDark { darkScore += 1 }
            else if p.isWhite { whiteScore += 1 }
        }

        if [tl, tc, tr, br, bc, bl].allSatisfy({ !$0.isWhite && $0.isClose(to: tl) }) {
            return .solid(tl.swiftColor)
        }
        let darkPixel = [tl, tr, bl, br].first(where: \.isDark) ?? Pixel(r: 18, g: 17, b: 16, a: 255)
        let darkColor = darkPixel.swiftColor

        if isLandscape {
            return .solid(darkScore > whiteScore ? darkColor : .white)
        }

        let topDark = tl.isDark && tr.isDark && tc.isDark
        let botDark = bl.isDark && br.isDark && bc.isDark
        let topWhite = tl.isWhite && tr.isWhite
        let botWhite = bl.isWhite && br.isWhite

        if topDark && !botDark && botWhite {
            return .verticalGradient([darkColor, darkColor, .white, .white])
        }
        if botDark && !topDark && topWhite {
            return .verticalGradient([.white, .white, darkColor, darkColor])
        }
        if darkScore >= whiteScore && darkScore >= 3 {
            return .solid(darkColor)
        }
        return .solid(.white)
    }
}

// MARK: - CBZ 内置 ComicInfo.xml 解析与文件名卷话号提取（源自 Aidoku ComicInfo + LocalFileNameParser）

struct ComicInfo: Hashable, Sendable {
    enum MangaDirection: String, Sendable {
        case unknown = "Unknown"
        case no = "No"
        case yes = "Yes"
        case yesAndRightToLeft = "YesAndRightToLeft"
    }

    var title: String?
    var series: String?
    var number: String?
    var count: Int?
    var volume: Int?
    var summary: String?
    var writer: String?
    var penciller: String?
    var translator: String?
    var languageIso: String?
    var manga: MangaDirection?

    var isRightToLeft: Bool {
        manga == .yesAndRightToLeft
    }

    static func load(from archive: BookEpubStreamArchive) -> ComicInfo? {
        guard let entry = archive.entryList.first(where: { $0.lowercased().hasSuffix("comicinfo.xml") }),
              let data = archive.readEntry(named: entry),
              let xml = String(data: data, encoding: .utf8) ?? String(data: data, encoding: .isoLatin1) else {
            return nil
        }
        return load(xmlString: xml)
    }

    static func load(xmlString: String) -> ComicInfo? {
        guard let data = xmlString.data(using: .utf8) else { return nil }
        final class Delegate: NSObject, XMLParserDelegate {
            var element = ""
            var buffer = ""
            var info = ComicInfo()

            func parser(_ parser: XMLParser, didStartElement elementName: String, namespaceURI: String?, qualifiedName qName: String?, attributes attributeDict: [String: String] = [:]) {
                element = elementName
                buffer = ""
            }

            func parser(_ parser: XMLParser, foundCharacters string: String) {
                buffer += string
            }

            func parser(_ parser: XMLParser, didEndElement elementName: String, namespaceURI: String?, qualifiedName qName: String?) {
                let val = buffer.trimmingCharacters(in: .whitespacesAndNewlines)
                if !val.isEmpty {
                    switch elementName {
                    case "Title": info.title = val
                    case "Series": info.series = val
                    case "Number": info.number = val
                    case "Count": info.count = Int(val)
                    case "Volume": info.volume = Int(val)
                    case "Summary": info.summary = val
                    case "Writer": info.writer = val
                    case "Penciller": info.penciller = val
                    case "Translator": info.translator = val
                    case "LanguageISO": info.languageIso = val
                    case "Manga": info.manga = MangaDirection(rawValue: val)
                    default: break
                    }
                }
                element = ""
                buffer = ""
            }
        }
        let del = Delegate()
        let parser = XMLParser(data: data)
        parser.delegate = del
        return parser.parse() ? del.info : nil
    }
}

enum ComicFileNameParser {
    static func parseVolumeNumber(from filename: String) -> Double? {
        let patterns = [
            #"(?:vol(?:ume)?\.?|v\.?|第)\s*(\d+(?:\.\d+)?)\s*(?:巻|卷)?"#,
            #"\bv(\d+(?:\.\d+)?)\b"#,
        ]
        return firstNumber(in: filename, patterns: patterns)
    }

    static func parseChapterNumber(from filename: String) -> Double? {
        let patterns = [
            #"(?:ch(?:apter)?\.?|c\.?|ep\.?|第)\s*(\d+(?:\.\d+)?)\s*(?:話|话|回)?"#,
            #"#(\d+(?:\.\d+)?)"#,
            #"\s-\s(\d+(?:\.\d+)?)(?:\s|$)"#,
        ]
        return firstNumber(in: filename, patterns: patterns)
    }

    private static func firstNumber(in text: String, patterns: [String]) -> Double? {
        let ns = text as NSString
        let range = NSRange(location: 0, length: ns.length)
        for p in patterns {
            guard let rx = try? NSRegularExpression(pattern: p, options: [.caseInsensitive]),
                  let m = rx.firstMatch(in: text, range: range),
                  m.numberOfRanges > 1 else { continue }
            let raw = ns.substring(with: m.range(at: 1))
            if let v = Double(raw) { return v }
        }
        return nil
    }
}

import Foundation
import Photos
import UIKit
import Vision

/// 端侧 Apple Vision OCR 结构化摘记（零原图字节离机）：
/// - 仅在前台或「充电 + Wi-Fi」时运行；
/// - `isNetworkAccessAllowed = false` 只读本机已缓存像素，绝不强拉 iCloud；
/// - 只在识别出小票/账单或白板/笔记（多行文字）时上传纯结构化文本 JSON 到 `/api/ingest`（`kind: "photo_ocr"`）。
struct PhotoOCRNotePayload: Encodable, Equatable {
    let asset_id: String
    let taken_at: String
    let note_kind: String
    let confidence: Double
    let summary: String
    let merchant: String
    let amount: Double?
    let currency: String
    let lines: [String]
}

struct PhotoOCRIngestEnvelope: Encodable, Equatable {
    let source: String
    let kind: String
    let urgency: String
    let external_id: String
    let payload: PhotoOCRNotePayload
}

final class ReceiptWhiteboardOCR {
    static let shared = ReceiptWhiteboardOCR()
    private static let seenKey = "photo_ocr.seenAssetIds.v1"
    private static let maxSeenStored = 400
    private static let maxAssetsPerPass = 6

    private let defaults: UserDefaults
    private var running = false

    init(defaults: UserDefaults = .standard) {
        self.defaults = defaults
    }

    /// 仅在前台或「充电 + Wi-Fi」允许运行端侧 Vision OCR，白天外出零后台耗电。
    static func shouldRunNow(appState: UIApplication.State, batteryState: UIDevice.BatteryState, networkState: String) -> Bool {
        if appState == .active { return true }
        let charging = (batteryState == .charging || batteryState == .full)
        return charging && networkState == "wifi"
    }

    /// 纯结构化解析函数（单测可直接覆盖）：把 Vision 文本行归类为 receipt / whiteboard，休闲风景/低字数直接跳过。
    static func extractStructuredNote(
        from rawLines: [String],
        confidence: Double,
        assetID: String,
        takenAt: Date,
        tz: TimeZone = .current
    ) -> PhotoOCRIngestEnvelope? {
        let lines = rawLines
            .map { $0.trimmingCharacters(in: .whitespacesAndNewlines) }
            .filter { $0.count >= 2 }
        guard !lines.isEmpty else { return nil }

        let joined = lines.joined(separator: "\n")
        let receiptCues = ["合計", "小計", "領収書", "お預り", "お釣り", "税込", "消費税", "TOTAL", "SUBTOTAL", "RECEIPT", "小票", "实付", "支付"]
        let hasReceiptCue = receiptCues.contains { joined.localizedCaseInsensitiveContains($0) }
        let amountMatch = parseMaxAmount(in: lines)

        let noteKind: String
        if hasReceiptCue || (amountMatch != nil && lines.count >= 3) {
            noteKind = "receipt"
        } else if lines.count >= 4 && joined.count >= 36 {
            noteKind = "whiteboard"
        } else {
            return nil
        }

        let merchant = noteKind == "receipt" ? String(lines.first?.prefix(80) ?? "") : ""
        let keptLines = Array(lines.prefix(12)).map { String($0.prefix(140)) }
        let summary = String(keptLines.prefix(4).joined(separator: " / ").prefix(400))
        let payload = PhotoOCRNotePayload(
            asset_id: String(assetID.prefix(120)),
            taken_at: TimeFmt.iso(takenAt, tz: tz),
            note_kind: noteKind,
            confidence: max(0.0, min(1.0, (confidence * 1000).rounded() / 1000)),
            summary: summary,
            merchant: merchant,
            amount: amountMatch?.amount,
            currency: amountMatch?.currency ?? "",
            lines: keptLines
        )
        return PhotoOCRIngestEnvelope(
            source: "iphone",
            kind: "photo_ocr",
            urgency: "quiet",
            external_id: "ocr:\(assetID)",
            payload: payload
        )
    }

    private static func parseMaxAmount(in lines: [String]) -> (amount: Double, currency: String)? {
        let pattern = #"(¥|￥|JP¥|CN¥|\$|€)\s*([0-9][0-9,]*(?:\.[0-9]{1,2})?)|([0-9][0-9,]*)\s*(円|元)"#
        guard let re = try? NSRegularExpression(pattern: pattern, options: []) else { return nil }
        var best: (Double, String)?
        for ln in lines {
            let ns = ln as NSString
            let matches = re.matches(in: ln, range: NSRange(location: 0, length: ns.length))
            for m in matches {
                var cur = "JPY"
                var numStr = ""
                if m.range(at: 2).location != NSNotFound {
                    let sym = ns.substring(with: m.range(at: 1))
                    numStr = ns.substring(with: m.range(at: 2)).replacingOccurrences(of: ",", with: "")
                    if sym == "CN¥" { cur = "CNY" }
                    else if sym == "$" { cur = "USD" }
                    else if sym == "€" { cur = "EUR" }
                } else if m.range(at: 3).location != NSNotFound {
                    numStr = ns.substring(with: m.range(at: 3)).replacingOccurrences(of: ",", with: "")
                    let unit = ns.substring(with: m.range(at: 4))
                    cur = (unit == "元") ? "CNY" : "JPY"
                }
                if let val = Double(numStr), val > 0, val < 5_000_000 {
                    if best == nil || val > best!.0 {
                        best = (val, cur)
                    }
                }
            }
        }
        return best
    }

    @MainActor
    func scanRecentIfEligible(api: APIClient, now: Date = Date(), tz: TimeZone = .current) async {
        guard !running else { return }
        guard PhotoSyncStatus.isAuthorized else { return }
        let appState = UIApplication.shared.applicationState
        let battState = UIDevice.current.batteryState
        let netState = DeviceSignalLogger.shared.currentNetworkState
        guard Self.shouldRunNow(appState: appState, batteryState: battState, networkState: netState) else { return }

        running = true
        defer { running = false }

        var seen = defaults.stringArray(forKey: Self.seenKey) ?? []
        var seenSet = Set(seen)

        let since = now.addingTimeInterval(-24 * 3600)
        let opts = PHFetchOptions()
        opts.predicate = NSPredicate(format: "mediaType == %d AND creationDate >= %@", PHAssetMediaType.image.rawValue, since as NSDate)
        opts.sortDescriptors = [NSSortDescriptor(key: "creationDate", ascending: false)]
        let result = PHAsset.fetchAssets(with: opts)

        var processed = 0
        for idx in 0..<result.count {
            if processed >= Self.maxAssetsPerPass { break }
            let asset = result.object(at: idx)
            let aid = asset.localIdentifier
            guard !seenSet.contains(aid) else { continue }
            processed += 1

            guard let cgImg = await loadLocalCGImage(for: asset) else { continue }
            let (lines, conf) = await recognizeText(in: cgImg)
            if let envelope = Self.extractStructuredNote(
                from: lines,
                confidence: conf,
                assetID: aid,
                takenAt: asset.creationDate ?? now,
                tz: tz
            ) {
                do {
                    _ = try await api.post("api/ingest", envelope)
                } catch {
                    // 上传失败时不记入 seen，留待下次重试
                    continue
                }
            }
            seen.append(aid)
            seenSet.insert(aid)
        }
        if seen.count > Self.maxSeenStored {
            seen = Array(seen.suffix(Self.maxSeenStored))
        }
        defaults.set(seen, forKey: Self.seenKey)
    }

    private func loadLocalCGImage(for asset: PHAsset) async -> CGImage? {
        await withCheckedContinuation { cont in
            let req = PHImageRequestOptions()
            req.isNetworkAccessAllowed = false
            req.deliveryMode = .highQualityFormat
            req.resizeMode = .fast
            req.isSynchronous = false
            var resumed = false
            PHImageManager.default().requestImage(
                for: asset,
                targetSize: CGSize(width: 1600, height: 1600),
                contentMode: .aspectFit,
                options: req
            ) { image, _ in
                guard !resumed else { return }
                resumed = true
                cont.resume(returning: image?.cgImage)
            }
        }
    }

    /// 供「拍纸片自动消化」调用：端侧直接提取日/中/英文字行，毫秒级喂给虹夏提炼截止日、待办或账目。
    static func recognizeLines(in image: UIImage) async -> [String] {
        let cgImage: CGImage? = image.cgImage ?? {
            let renderer = UIGraphicsImageRenderer(size: image.size)
            return renderer.image { _ in image.draw(at: .zero) }.cgImage
        }()
        guard let cgImage else { return [] }
        let (lines, _) = await shared.recognizeText(in: cgImage)
        return lines
            .map { $0.trimmingCharacters(in: .whitespacesAndNewlines) }
            .filter { !$0.isEmpty }
    }

    private func recognizeText(in cgImage: CGImage) async -> ([String], Double) {
        await withCheckedContinuation { cont in
            DispatchQueue.global(qos: .utility).async {
                let req = VNRecognizeTextRequest()
                req.recognitionLevel = .accurate
                req.recognitionLanguages = ["ja-JP", "zh-Hans", "en-US"]
                req.usesLanguageCorrection = true
                let handler = VNImageRequestHandler(cgImage: cgImage, options: [:])
                do {
                    try handler.perform([req])
                    let obs = req.results ?? []
                    var lines: [String] = []
                    var confSum = 0.0
                    for o in obs {
                        if let cand = o.topCandidates(1).first {
                            lines.append(cand.string)
                            confSum += Double(cand.confidence)
                        }
                    }
                    let avgConf = obs.isEmpty ? 0.0 : confSum / Double(obs.count)
                    cont.resume(returning: (lines, avgConf))
                } catch {
                    cont.resume(returning: ([], 0.0))
                }
            }
        }
    }
}

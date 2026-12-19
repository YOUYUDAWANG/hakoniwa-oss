import AppIntents
import Photos
import UIKit

/// 快捷指令 / 轻点手机背面两下：一键把剪贴板文字或最近 5 分钟内刚截的图秒喂给箱庭（虹夏）。
struct QuickFeedClipboardOrScreenshotIntent: AppIntent {
    static let title: LocalizedStringResource = "投喂剪贴板或最新截图给箱庭"
    static let description = IntentDescription("自动抓取当前剪贴板文字，或最近 5 分钟内刚拍的系统截图，直接发送到箱庭。")
    static let openAppWhenRun: Bool = true

    func perform() async throws -> some IntentResult {
        let defaults = UserDefaults(suiteName: SharedSpaceConstants.appGroupID)
        let clip = await MainActor.run { UIPasteboard.general.string?.trimmingCharacters(in: .whitespacesAndNewlines) ?? "" }
        if !clip.isEmpty {
            defaults?.set(clip, forKey: "hibi.pendingQuickFeedText")
            defaults?.set("quick-feed-text", forKey: "hibi.pendingControlAction")
            return .result()
        }
        // 若剪贴板为空，尝试抓最近 5 分钟内的最新一张系统截图
        defaults?.set("quick-feed-screenshot", forKey: "hibi.pendingControlAction")
        return .result()
    }
}

/// 供主 App 消费「最近 5 分钟内最新截图」辅助方法
enum RecentScreenshotFetcher {
    static func fetchLatestScreenshotData(withinSeconds: TimeInterval = 300) async -> Data? {
        let status = PHPhotoLibrary.authorizationStatus(for: .readWrite)
        guard status == .authorized || status == .limited else { return nil }
        let opts = PHFetchOptions()
        opts.sortDescriptors = [NSSortDescriptor(key: "creationDate", ascending: false)]
        opts.fetchLimit = 1
        opts.predicate = NSPredicate(
            format: "(mediaSubtype & %d) != 0 AND creationDate >= %@",
            PHAssetMediaSubtype.photoScreenshot.rawValue,
            Date().addingTimeInterval(-withinSeconds) as NSDate
        )
        guard let asset = PHAsset.fetchAssets(with: .image, options: opts).firstObject else { return nil }
        return await withCheckedContinuation { cont in
            let reqOpts = PHImageRequestOptions()
            reqOpts.isNetworkAccessAllowed = true
            reqOpts.deliveryMode = .highQualityFormat
            PHImageManager.default().requestImageDataAndOrientation(for: asset, options: reqOpts) { data, _, _, _ in
                cont.resume(returning: data)
            }
        }
    }
}

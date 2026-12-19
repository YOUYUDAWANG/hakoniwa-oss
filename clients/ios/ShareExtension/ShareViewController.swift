import ImageIO
import SwiftUI
import UIKit
import UniformTypeIdentifiers
#if HIBI_UNIT_TESTS
@testable import Hibi
#endif

@MainActor
final class ShareSessionModel: ObservableObject {
    @Published var loadingItems = true
    @Published var sending = false
    @Published var sentDone = false
    @Published var errorMessage: String?

    @Published var note: String = ""
    @Published var sharedURL: String = ""
    @Published var pageTitle: String = ""
    @Published var sharedText: String = ""
    @Published var thumbnails: [UIImage] = []
    @Published var sharedBookFiles: [(name: String, url: URL)] = []
    @Published var parsingReceipt = false
    @Published var receiptDraft: SharedReceiptDraft?
    @Published var receiptAmountText: String = ""
    private var jpegs: [Data] = []
    static let ebookExts: Set<String> = ["epub", "txt", "mobi", "azw3", "fb2", "cbz", "pdf"]

    let credentials: SharedCredentials?

    init() {
        self.credentials = SharedSpaceBridge.shared.loadCredentials()
    }

    var modeHint: String {
        guard let creds = credentials else { return "需先在箱庭登录" }
        if !sharedBookFiles.isEmpty { return "导入箱庭书库" }
        if creds.hasSession { return "直达箱庭对话" }
        if creds.hasAPIKey { return "静默收进箱庭" }
        return "需先配置凭证"
    }

    var canScanReceipt: Bool {
        !loadingItems && !sending && !sentDone && !parsingReceipt && !jpegs.isEmpty && sharedBookFiles.isEmpty && (credentials?.hasSession == true)
    }

    var canSubmit: Bool {
        guard !loadingItems, !sending, !sentDone, !parsingReceipt else { return false }
        if !sharedBookFiles.isEmpty { return credentials?.hasSession == true }
        if receiptDraft != nil {
            guard let amt = Double(receiptAmountText.trimmingCharacters(in: .whitespacesAndNewlines)) else { return false }
            return amt > 0
        }
        let draft = makeDraft()
        return !draft.isEmpty
    }

    func scanAsReceipt() async {
        guard let creds = credentials, creds.hasSession, let firstJPEG = jpegs.first else { return }
        parsingReceipt = true
        errorMessage = nil
        do {
            let parsed = try await SharedQuickShareService().parseReceipt(
                jpeg: firstJPEG,
                defaultBook: "个人收支",
                hint: note,
                credentials: creds
            )
            receiptDraft = parsed
            receiptAmountText = parsed.amount == floor(parsed.amount) ? String(Int(parsed.amount)) : String(parsed.amount)
            UINotificationFeedbackGenerator().notificationOccurred(.success)
        } catch {
            errorMessage = error.localizedDescription
        }
        parsingReceipt = false
    }

    func makeDraft() -> QuickShareDraft {
        QuickShareDraft(
            note: note,
            sharedText: sharedText,
            sharedURL: sharedURL,
            pageTitle: pageTitle,
            imagesJPEG: jpegs
        )
    }

    func extract(from items: [NSExtensionItem]) async {
        var foundURL = ""
        var foundTitle = ""
        var foundTexts: [String] = []
        var foundThumbs: [UIImage] = []
        var foundJPEGs: [Data] = []
        var foundBooks: [(name: String, url: URL)] = []

        for item in items {
            if foundTitle.isEmpty, let title = item.attributedTitle?.string.trimmingCharacters(in: .whitespacesAndNewlines), !title.isEmpty {
                foundTitle = title
            }
            if let bodyAttr = item.attributedContentText?.string.trimmingCharacters(in: .whitespacesAndNewlines), !bodyAttr.isEmpty {
                foundTexts.append(bodyAttr)
            }
            for provider in item.attachments ?? [] {
                if foundBooks.count < 5, let book = await Self.loadEbookFile(from: provider) {
                    foundBooks.append(book)
                    continue
                }
                if foundJPEGs.count < 4, provider.hasItemConformingToTypeIdentifier(UTType.image.identifier) {
                    if let pair = await Self.loadCompressedImage(from: provider) {
                        foundThumbs.append(pair.thumbnail)
                        foundJPEGs.append(pair.jpeg)
                        continue
                    }
                }
                if foundURL.isEmpty, provider.hasItemConformingToTypeIdentifier(UTType.url.identifier) {
                    if let url = await Self.loadURL(from: provider), !url.isFileURL {
                        foundURL = url.absoluteString
                        continue
                    }
                }
                if provider.hasItemConformingToTypeIdentifier(UTType.plainText.identifier) {
                    if let txt = await Self.loadText(from: provider) {
                        let clean = txt.trimmingCharacters(in: .whitespacesAndNewlines)
                        if !clean.isEmpty {
                            if foundURL.isEmpty, let u = URL(string: clean), (u.scheme == "http" || u.scheme == "https") {
                                foundURL = clean
                            } else if !foundTexts.contains(clean) {
                                foundTexts.append(clean)
                            }
                        }
                    }
                }
            }
        }

        let mergedText = foundTexts
            .filter { $0 != foundURL && $0 != foundTitle }
            .joined(separator: "\n")

        self.pageTitle = String(foundTitle.prefix(200))
        self.sharedURL = String(foundURL.prefix(1000))
        self.sharedText = String(mergedText.prefix(3500))
        self.thumbnails = foundThumbs
        self.jpegs = foundJPEGs
        self.sharedBookFiles = foundBooks
        self.loadingItems = false
    }

    func submit(onComplete: @escaping () -> Void) async {
        guard let creds = credentials, (creds.hasSession || creds.hasAPIKey) else {
            errorMessage = QuickShareError.missingCredentials.localizedDescription
            return
        }
        if !sharedBookFiles.isEmpty {
            sending = true
            errorMessage = nil
            do {
                let svc = SharedQuickShareService()
                for item in sharedBookFiles {
                    try await svc.uploadBookFile(fileURL: item.url, filename: item.name, credentials: creds)
                    try? FileManager.default.removeItem(at: item.url)
                }
                sending = false
                sentDone = true
                UINotificationFeedbackGenerator().notificationOccurred(.success)
                try? await Task.sleep(nanoseconds: 140_000_000)
                onComplete()
            } catch {
                sending = false
                errorMessage = error.localizedDescription
            }
            return
        }
        let draft = makeDraft()
        guard !draft.isEmpty else {
            errorMessage = QuickShareError.emptyContent.localizedDescription
            return
        }
        sending = true
        errorMessage = nil
        do {
            if var rDraft = receiptDraft {
                guard let amt = Double(receiptAmountText.trimmingCharacters(in: .whitespacesAndNewlines)), amt > 0 else {
                    sending = false
                    errorMessage = "请确认大于 0 的金额"
                    return
                }
                rDraft.amount = amt
                try await SharedQuickShareService().saveReceiptDraft(rDraft, credentials: creds)
            } else {
                _ = try await SharedQuickShareService().deliver(draft, credentials: creds)
            }
            sending = false
            sentDone = true
            UINotificationFeedbackGenerator().notificationOccurred(.success)
            try? await Task.sleep(nanoseconds: 140_000_000)
            onComplete()
        } catch {
            sending = false
            errorMessage = error.localizedDescription
        }
    }

    // MARK: - NSItemProvider 内存安全提取与降采样

    private static func loadEbookFile(from provider: NSItemProvider) async -> (name: String, url: URL)? {
        let typeIDs = [
            "org.idpf.epub-container",
            UTType.fileURL.identifier,
            UTType.data.identifier,
            UTType.item.identifier,
        ]
        guard let matched = typeIDs.first(where: { provider.hasItemConformingToTypeIdentifier($0) }) else {
            return nil
        }
        // 纯图片与网页链接不作为电子书文件处理
        if provider.hasItemConformingToTypeIdentifier(UTType.image.identifier) && !provider.hasItemConformingToTypeIdentifier("org.idpf.epub-container") {
            return nil
        }
        return await withCheckedContinuation { cont in
            provider.loadFileRepresentation(forTypeIdentifier: matched) { fileURL, _ in
                guard let fileURL else { cont.resume(returning: nil); return }
                let ext = fileURL.pathExtension.lowercased()
                guard Self.ebookExts.contains(ext) else { cont.resume(returning: nil); return }
                let name = fileURL.lastPathComponent
                let dest = FileManager.default.temporaryDirectory.appendingPathComponent("share-\(UUID().uuidString)-\(name)")
                do {
                    try FileManager.default.copyItem(at: fileURL, to: dest)
                    cont.resume(returning: (name, dest))
                } catch {
                    cont.resume(returning: nil)
                }
            }
        }
    }

    private static func loadURL(from provider: NSItemProvider) async -> URL? {
        await withCheckedContinuation { cont in
            provider.loadItem(forTypeIdentifier: UTType.url.identifier, options: nil) { item, _ in
                if let url = item as? URL {
                    cont.resume(returning: url)
                } else if let data = item as? Data, let str = String(data: data, encoding: .utf8), let url = URL(string: str) {
                    cont.resume(returning: url)
                } else {
                    cont.resume(returning: nil)
                }
            }
        }
    }

    private static func loadText(from provider: NSItemProvider) async -> String? {
        await withCheckedContinuation { cont in
            provider.loadItem(forTypeIdentifier: UTType.plainText.identifier, options: nil) { item, _ in
                if let str = item as? String {
                    cont.resume(returning: str)
                } else if let data = item as? Data, let str = String(data: data, encoding: .utf8) {
                    cont.resume(returning: str)
                } else {
                    cont.resume(returning: nil)
                }
            }
        }
    }

    private static func loadCompressedImage(from provider: NSItemProvider) async -> (thumbnail: UIImage, jpeg: Data)? {
        await withCheckedContinuation { cont in
            provider.loadFileRepresentation(forTypeIdentifier: UTType.image.identifier) { fileURL, _ in
                if let fileURL, let src = CGImageSourceCreateWithURL(fileURL as CFURL, nil) {
                    let result = autoreleasepool { downsampleSource(src) }
                    cont.resume(returning: result)
                    return
                }
                provider.loadItem(forTypeIdentifier: UTType.image.identifier, options: nil) { item, _ in
                    let result: (thumbnail: UIImage, jpeg: Data)? = autoreleasepool {
                        if let url = item as? URL, let src = CGImageSourceCreateWithURL(url as CFURL, nil) {
                            return downsampleSource(src)
                        } else if let data = item as? Data, let src = CGImageSourceCreateWithData(data as CFData, nil) {
                            return downsampleSource(src)
                        } else if let image = item as? UIImage {
                            let full = resizeUIImage(image, maxPixel: 1600)
                            let thumb = resizeUIImage(image, maxPixel: 240)
                            if let jpg = full.jpegData(compressionQuality: 0.80) {
                                return (thumb, jpg)
                            }
                        }
                        return nil
                    }
                    cont.resume(returning: result)
                }
            }
        }
    }

    nonisolated private static func downsampleSource(_ src: CGImageSource) -> (thumbnail: UIImage, jpeg: Data)? {
        let fullOpts: [CFString: Any] = [
            kCGImageSourceCreateThumbnailFromImageAlways: true,
            kCGImageSourceCreateThumbnailWithTransform: true,
            kCGImageSourceShouldCacheImmediately: true,
            kCGImageSourceThumbnailMaxPixelSize: 1600,
        ]
        let thumbOpts: [CFString: Any] = [
            kCGImageSourceCreateThumbnailFromImageAlways: true,
            kCGImageSourceCreateThumbnailWithTransform: true,
            kCGImageSourceThumbnailMaxPixelSize: 240,
        ]
        guard let fullCG = CGImageSourceCreateThumbnailAtIndex(src, 0, fullOpts as CFDictionary) else { return nil }
        let fullImg = UIImage(cgImage: fullCG)
        let thumbCG = CGImageSourceCreateThumbnailAtIndex(src, 0, thumbOpts as CFDictionary) ?? fullCG
        let thumbImg = UIImage(cgImage: thumbCG)
        guard let jpg = fullImg.jpegData(compressionQuality: 0.80) else { return nil }
        return (thumbImg, jpg)
    }

    nonisolated private static func resizeUIImage(_ image: UIImage, maxPixel: CGFloat) -> UIImage {
        let pixelW = image.size.width * image.scale
        let pixelH = image.size.height * image.scale
        let longest = max(pixelW, pixelH)
        guard longest > maxPixel, longest > 0 else { return image }
        let ratio = maxPixel / longest
        let size = CGSize(width: round(pixelW * ratio), height: round(pixelH * ratio))
        let fmt = UIGraphicsImageRendererFormat.default()
        fmt.scale = 1
        return UIGraphicsImageRenderer(size: size, format: fmt).image { _ in
            image.draw(in: CGRect(origin: .zero, size: size))
        }
    }
}

@objc(ShareViewController)
final class ShareViewController: UIViewController {
    private let shareModel = ShareSessionModel()

    override func viewDidLoad() {
        super.viewDidLoad()
        view.backgroundColor = UIColor { traits in
            traits.userInterfaceStyle == .light
                ? UIColor(red: 0xFA / 255.0, green: 0xF9 / 255.0, blue: 0xF7 / 255.0, alpha: 1.0)
                : UIColor(red: 0x12 / 255.0, green: 0x11 / 255.0, blue: 0x10 / 255.0, alpha: 1.0)
        }

        let rootView = ShareSheetView(
            model: shareModel,
            onCancel: { [weak self] in
                self?.extensionContext?.cancelRequest(withError: NSError(domain: "org.hakoniwa.hibi.share", code: 0))
            },
            onComplete: { [weak self] in
                self?.extensionContext?.completeRequest(returningItems: nil)
            }
        )

        let host = UIHostingController(rootView: rootView)
        addChild(host)
        host.view.translatesAutoresizingMaskIntoConstraints = false
        host.view.backgroundColor = .clear
        view.addSubview(host.view)
        NSLayoutConstraint.activate([
            host.view.leadingAnchor.constraint(equalTo: view.leadingAnchor),
            host.view.trailingAnchor.constraint(equalTo: view.trailingAnchor),
            host.view.topAnchor.constraint(equalTo: view.topAnchor),
            host.view.bottomAnchor.constraint(equalTo: view.bottomAnchor),
        ])
        host.didMove(toParent: self)

        let items = (extensionContext?.inputItems as? [NSExtensionItem]) ?? []
        Task { @MainActor in
            await shareModel.extract(from: items)
        }
    }
}

import Photos
import SwiftUI
import UIKit
import UniformTypeIdentifiers

struct HakoniwaLightboxItem: Identifiable, Equatable {
    let id = UUID()
    var image: UIImage
    var gifData: Data?
    var title: String
    var sourcePath: String?

    static func == (lhs: Self, rhs: Self) -> Bool {
        lhs.id == rhs.id
    }
}

/// 原生全屏无框沉浸看图层（对齐系统「照片」与 PinPix：双指/双击硬件缩放、1x 下拉跟手缩回关闭、单击显隐工具胶囊）。
struct HakoniwaImageLightbox: View {
    @Environment(HakoniwaModel.self) private var life
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    let item: HakoniwaLightboxItem
    var onClose: () -> Void

    @State private var chromeVisible = true
    @State private var dragOffset: CGSize = .zero
    @State private var isZoomed = false
    @State private var saving = false
    @State private var savedToast: String?
    @State private var sharingFile: SharedOriginal?
    @State private var shareFileURL: URL?

    private struct SharedOriginal: Identifiable {
        let url: URL
        var id: URL { url }
    }

    private var backdropOpacity: Double {
        let dist = max(0, dragOffset.height)
        return max(0.22, 1.0 - Double(dist) / 340.0)
    }

    private var dragScale: CGFloat {
        guard !reduceMotion else { return 1 }
        let dist = max(0, dragOffset.height)
        return max(0.84, 1.0 - dist / 1400.0)
    }

    var body: some View {
        ZStack {
            Color.black
                .opacity(backdropOpacity)
                .ignoresSafeArea()
                .onTapGesture {
                    withAnimation(reduceMotion ? nil : HakoniwaTheme.quick) { chromeVisible.toggle() }
                }

            ZoomableImageScrollContainer(
                image: item.image,
                gifData: item.gifData,
                isZoomed: $isZoomed,
                onSingleTap: {
                    withAnimation(reduceMotion ? nil : HakoniwaTheme.quick) { chromeVisible.toggle() }
                }
            )
            .ignoresSafeArea()
            .offset(x: dragOffset.width * 0.25, y: max(0, dragOffset.height))
            .scaleEffect(dragScale)
            .gesture(
                DragGesture(minimumDistance: 14)
                    .onChanged { val in
                        guard !isZoomed, val.translation.height > 0,
                              val.translation.height > abs(val.translation.width) else {
                            dragOffset = .zero
                            return
                        }
                        dragOffset = val.translation
                    }
                    .onEnded { val in
                        if !isZoomed && dragOffset.height > 0 &&
                            (val.translation.height > 88 || val.predictedEndTranslation.height > 180) {
                            HibiHaptics.light()
                            onClose()
                        } else {
                            withAnimation(reduceMotion ? nil : HakoniwaTheme.snappy) {
                                dragOffset = .zero
                            }
                        }
                    }
            )

            if chromeVisible && dragOffset == .zero {
                VStack {
                    HStack {
                        Spacer()
                        Button {
                            HibiHaptics.light()
                            onClose()
                        } label: {
                            Image(systemName: "xmark")
                                .font(.system(size: 15, weight: .semibold))
                                .foregroundStyle(.white)
                                .frame(width: 40, height: 40)
                                .background(.black.opacity(0.45), in: Circle())
                                .overlay(Circle().strokeBorder(.white.opacity(0.18), lineWidth: 0.75))
                        }
                        .buttonStyle(HakoniwaPressStyle(scale: 0.92))
                        .accessibilityLabel("关闭大图")
                    }
                    .padding(.horizontal, 18)
                    .padding(.top, 8)

                    Spacer()

                    if let toast = savedToast {
                        Text(toast)
                            .hkFont(13.5, .medium)
                            .foregroundStyle(.white)
                            .padding(.horizontal, 16)
                            .padding(.vertical, 8)
                            .background(.black.opacity(0.72), in: Capsule())
                            .padding(.bottom, 10)
                            .transition(.opacity)
                    }

                    bottomActionPill
                        .padding(.bottom, 16)
                }
                .transition(.opacity)
            }
        }
        .statusBarHidden(!chromeVisible)
        .sheet(item: $sharingFile, onDismiss: removeShareFile) { file in
            OriginalImageShareSheet(url: file.url)
        }
    }

    private var bottomActionPill: some View {
        HStack(spacing: 18) {
            Button {
                saveToPhotoLibrary()
            } label: {
                HStack(spacing: 6) {
                    Image(systemName: "arrow.down.to.line")
                        .font(.system(size: 14, weight: .semibold))
                    Text(saving ? "正在取图…" : item.sourcePath == nil ? "存相册" : "存原图")
                        .hkFont(13.5, .medium)
                }
                .foregroundStyle(.white)
                .padding(.horizontal, 12)
                .frame(minHeight: 40)
                .contentShape(Rectangle())
            }
            .buttonStyle(HakoniwaPressStyle())
            .disabled(saving)

            Button {
                shareOriginal()
            } label: {
                HStack(spacing: 6) {
                    Image(systemName: "square.and.arrow.up")
                        .font(.system(size: 14, weight: .semibold))
                    Text("分享")
                }
                .hkFont(13.5, .medium)
                .foregroundStyle(.white)
                .padding(.horizontal, 12)
                .frame(minHeight: 40)
                .contentShape(Rectangle())
            }
            .buttonStyle(HakoniwaPressStyle())
            .disabled(saving)
        }
        .padding(.horizontal, 10)
        .background(.black.opacity(0.52), in: Capsule())
        .overlay(Capsule().strokeBorder(.white.opacity(0.18), lineWidth: 0.75))
    }

    private func original() async -> HakoniwaImageOriginal? {
        await HakoniwaImageOriginal.load(sourcePath: item.sourcePath, local: {
            if let data = item.gifData { return (data, "image/gif") }
            return item.image.pngData().map { ($0, "image/png") }
        }, fetch: { path in
            await life.fetchOwnMedia(path)
        })
    }

    private func shareOriginal() {
        guard !saving else { return }
        saving = true
        HibiHaptics.light()
        Task { @MainActor in
            defer { saving = false }
            let fetched = await original()
            guard life.activeLightbox?.id == item.id else { return }
            guard let original = fetched else {
                showToast("暂时取不到原图，请重试")
                return
            }
            let url = FileManager.default.temporaryDirectory
                .appendingPathComponent("hakoniwa-original-\(UUID().uuidString).\(original.fileExtension)")
            do {
                try original.data.write(to: url, options: .atomic)
                shareFileURL = url
                sharingFile = SharedOriginal(url: url)
            } catch {
                showToast("没能准备分享，请重试")
            }
        }
    }

    private func removeShareFile() {
        if let url = shareFileURL { try? FileManager.default.removeItem(at: url) }
        shareFileURL = nil
    }

    private func saveToPhotoLibrary() {
        guard !saving else { return }
        saving = true
        HibiHaptics.light()
        Task { @MainActor in
            defer { saving = false }
            let status = await PHPhotoLibrary.requestAuthorization(for: .addOnly)
            guard status == .authorized || status == .limited else {
                showToast("请在系统设置里允许添加到相册")
                return
            }
            let fetched = await original()
            guard life.activeLightbox?.id == item.id else { return }
            guard let original = fetched else {
                showToast("暂时取不到原图，请重试")
                return
            }
            do {
                try await PHPhotoLibrary.shared().performChanges {
                    let request = PHAssetCreationRequest.forAsset()
                    let options = PHAssetResourceCreationOptions()
                    options.originalFilename = "hakoniwa.\(original.fileExtension)"
                    request.addResource(with: .photo, data: original.data, options: options)
                }
                HibiHaptics.selection()
                showToast("已存入系统相册")
            } catch {
                showToast("保存没成功，请重试")
            }
        }
    }

    private func showToast(_ text: String) {
        withAnimation(reduceMotion ? nil : HakoniwaTheme.quick) { savedToast = text }
        Task { @MainActor in
            try? await Task.sleep(for: .seconds(1.8))
            if savedToast == text {
                withAnimation(reduceMotion ? nil : HakoniwaTheme.quick) { savedToast = nil }
            }
        }
    }
}


/// Export is intentionally separate from the downsampled preview and its cache.
struct HakoniwaImageOriginal: Equatable, Sendable {
    let data: Data
    let fileExtension: String

    @MainActor
    static func load(
        sourcePath: String?,
        local: () -> (data: Data, mime: String)?,
        fetch: (String) async -> (data: Data, mime: String)?
    ) async -> Self? {
        let media: (data: Data, mime: String)?
        if let sourcePath, sourcePath.lowercased().hasPrefix("data:image/") {
            guard let comma = sourcePath.firstIndex(of: ",") else { return nil }
            let fields = sourcePath[sourcePath.index(sourcePath.startIndex, offsetBy: 5)..<comma].lowercased().split(separator: ";")
            guard let mime = fields.first, fields.last == "base64",
                  let data = Data(base64Encoded: String(sourcePath[sourcePath.index(after: comma)...])) else { return nil }
            media = (data, String(mime))
        } else if let sourcePath {
            // A revoked, gone or unreachable protected source must never export the preview instead.
            media = await fetch(sourcePath)
        } else {
            media = local()
        }
        guard let media, !media.data.isEmpty,
              media.mime.hasPrefix("image/"), let ext = UTType(mimeType: media.mime)?.preferredFilenameExtension
        else { return nil }
        return .init(data: media.data, fileExtension: ext)
    }
}

private struct OriginalImageShareSheet: UIViewControllerRepresentable {
    let url: URL

    func makeUIViewController(context: Context) -> UIActivityViewController {
        UIActivityViewController(activityItems: [url], applicationActivities: nil)
    }

    func updateUIViewController(_ controller: UIActivityViewController, context: Context) {}
}

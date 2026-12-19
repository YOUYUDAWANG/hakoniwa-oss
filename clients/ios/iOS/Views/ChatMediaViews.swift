import ImageIO
import SafariServices
import SwiftUI
import UIKit

/// Markdown 内嵌媒体渲染入口：支持箱庭自有图片（含 GIF 动图）、内联音频播放条、原生视频播放器、智能文件预览及外链图片安全跳转。
struct HakoniwaInlineMediaBlockView: View {
    let kind: ChatInlineMediaKind
    let target: String
    let label: String

    @Environment(\.hkPalette) private var palette
    @State private var showExternalSafari = false

    var body: some View {
        switch kind {
        case .image:
            HakoniwaChatImageView(path: target, label: label)
        case .audio:
            HakoniwaAudioPlayerCard(path: target, title: label)
        case .video:
            HakoniwaVideoPlayerCard(path: target, title: label)
        case .file:
            HakoniwaSmartFileCard(path: target, name: label, knownMime: "")
                .id(target)
        case .externalImage:
            if let url = URL(string: target), url.scheme == "https" || url.scheme == "http" {
                Button {
                    HibiHaptics.light()
                    showExternalSafari = true
                } label: {
                    HStack(spacing: 7) {
                        Image(systemName: "photo.on.rectangle")
                            .hkFont(13, .semibold)
                            .foregroundStyle(palette.accentText)
                        Text(label.isEmpty ? "查看外部图片" : label)
                            .hkFont(13.5, .medium)
                            .foregroundStyle(palette.inkPrimary)
                            .lineLimit(1)
                        Image(systemName: "arrow.up.right")
                            .hkFont(11, .semibold)
                            .foregroundStyle(palette.inkMuted)
                    }
                    .padding(.horizontal, 12)
                    .padding(.vertical, 8)
                    .background(palette.surface, in: Capsule())
                    .overlay(Capsule().strokeBorder(palette.divider, lineWidth: 0.75))
                }
                .buttonStyle(HakoniwaPressStyle())
                .sheet(isPresented: $showExternalSafari) {
                    SafariPreviewView(url: url).ignoresSafeArea()
                }
            }
        }
    }
}

/// 消息附件统一视图：根据类型或真实响应头渲染图片/动图、音频条、视频播放器或可点开的 QuickLook 文档。
struct HakoniwaMessageAttachmentView: View {
    let attachment: ChatMessage.MediaAttachment

    var body: some View {
        switch attachment.kind {
        case .image:
            HakoniwaChatImageView(path: attachment.path, label: attachment.name)
        case .audio:
            HakoniwaAudioPlayerCard(path: attachment.path, title: attachment.name)
        case .video:
            HakoniwaVideoPlayerCard(path: attachment.path, title: attachment.name)
        case .document:
            HakoniwaSmartFileCard(path: attachment.path, name: attachment.name, knownMime: attachment.mime)
        }
    }
}

/// 原生图片与 GIF 动图气泡组件（支持 ImageIO 硬件帧动画与点击全屏双指缩放预览/存相册）。
struct HakoniwaChatImageView: View {
    @Environment(HakoniwaModel.self) private var life
    @Environment(\.hkPalette) private var palette
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    let path: String
    var label: String = "图片"

    @State private var staticImage: UIImage?
    @State private var gifData: Data?
    @State private var upgradedKind: ChatMessage.MediaAttachment.Kind?
    @State private var failed = false
    @State private var retryTick = 0
    @State private var previewPath: String?

    var body: some View {
        Group {
            if upgradedKind == .audio {
                HakoniwaAudioPlayerCard(path: path, title: label)
            } else if upgradedKind == .video {
                HakoniwaVideoPlayerCard(path: path, title: label)
            } else if let gifData, !reduceMotion, let staticImage {
                Button { openPreview() } label: {
                    let ratio = max(0.35, min(2.4, staticImage.size.width / max(1, staticImage.size.height)))
                    AnimatedGIFImageView(data: gifData)
                        .aspectRatio(ratio, contentMode: .fit)
                        .frame(maxWidth: 256, maxHeight: 320)
                        .clipShape(RoundedRectangle(cornerRadius: 14, style: .continuous))
                        .overlay(
                            RoundedRectangle(cornerRadius: 14, style: .continuous)
                                .strokeBorder(palette.divider, lineWidth: 0.75)
                        )
                }
                .buttonStyle(HakoniwaPressStyle(scale: 0.985))
                .accessibilityLabel("\(label)，动图，点开看大图")
            } else if let staticImage {
                Button { openPreview() } label: {
                    Image(uiImage: staticImage)
                        .resizable()
                        .scaledToFit()
                        .frame(maxWidth: 256, maxHeight: 320)
                        .clipShape(RoundedRectangle(cornerRadius: 14, style: .continuous))
                        .overlay(
                            RoundedRectangle(cornerRadius: 14, style: .continuous)
                                .strokeBorder(palette.divider, lineWidth: 0.75)
                        )
                }
                .buttonStyle(HakoniwaPressStyle(scale: 0.985))
                .accessibilityLabel("\(label)，点开看大图")
            } else if failed {
                Button {
                    HibiHaptics.light()
                    retryTick += 1
                } label: {
                    RoundedRectangle(cornerRadius: 14, style: .continuous)
                        .fill(palette.surface)
                        .frame(width: 152, height: 96)
                        .overlay {
                            VStack(spacing: 4) {
                                Image(systemName: "arrow.clockwise")
                                    .hkFont(16, .semibold)
                                    .foregroundStyle(palette.inkSecondary)
                                Text("图片没取到 · 点此重试")
                                    .hkFont(12)
                                    .foregroundStyle(palette.inkMuted)
                            }
                        }
                }
                .buttonStyle(.plain)
                .accessibilityLabel("图片加载失败，点此重试")
            } else {
                RoundedRectangle(cornerRadius: 14, style: .continuous)
                    .fill(palette.surface)
                    .frame(width: 148, height: 104)
                    .overlay(ProgressView().tint(palette.inkMuted))
            }
        }
        .disabled(previewPath != nil)
        .overlay { if previewPath == path { ProgressView().padding(8).background(.thinMaterial, in: Circle()) } }
        .task(id: "\(path)#\(retryTick)") {
            await loadMedia()
        }
    }

    private func loadMedia() async {
        let preview = previewPath == path
        defer { if previewPath == path { previewPath = nil } }
        failed = false
        let protected = life.needsAttachmentCheck(path)
        if protected && !preview {
            staticImage = nil
            gifData = nil
            upgradedKind = nil
        }
        if staticImage == nil, let cached = life.cachedOwnImage(path) {
            staticImage = cached
            return
        }
        guard let fetched = await life.fetchOwnMedia(path) else {
            guard !Task.isCancelled else { return }
            if !protected, let fallback = await life.loadAnyOwnImage(path) {
                staticImage = fallback
            } else {
                staticImage = nil
                gifData = nil
                failed = true
            }
            return
        }
        guard !Task.isCancelled else { return }
        gifData = nil
        if fetched.mime.hasPrefix("audio/") {
            upgradedKind = .audio
            return
        }
        if fetched.mime.hasPrefix("video/") {
            upgradedKind = .video
            return
        }
        let isGIF = fetched.mime == "image/gif" || Self.hasGIFHeader(fetched.data)
        if isGIF, let img = UIImage(data: fetched.data) {
            staticImage = img
            gifData = fetched.data
        } else if let img = await life.decodeAndCacheImage(data: fetched.data, cacheKey: path) {
            staticImage = img
        } else {
            guard !Task.isCancelled else { return }
            staticImage = nil
            failed = true
        }
        if preview, !Task.isCancelled { presentPreview() }
    }

    private func openPreview() {
        guard previewPath == nil else { return }
        HibiHaptics.light()
        hkDismissKeyboard()
        if life.needsAttachmentCheck(path) {
            previewPath = path
            retryTick += 1
        } else {
            presentPreview()
        }
    }

    private func presentPreview() {
        guard let staticImage else { return }
        life.presentLightbox(image: staticImage, gifData: gifData, title: label, sourcePath: path)
    }

    private static func hasGIFHeader(_ data: Data) -> Bool {
        guard data.count >= 6 else { return false }
        let prefix = String(decoding: data.prefix(6), as: UTF8.self)
        return prefix == "GIF87a" || prefix == "GIF89a"
    }
}

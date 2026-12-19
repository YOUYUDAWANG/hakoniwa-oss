import PhotosUI
import SwiftUI
import UIKit
import UniformTypeIdentifiers

/// 相册视频导出桥：零内存暴涨地把 PhotosPicker 选中的视频拷入临时文件再走标准上传管线。
struct PickedMovieTransferable: Transferable {
    let url: URL

    static var transferRepresentation: some TransferRepresentation {
        FileRepresentation(importedContentType: .movie) { received in
            let ext = received.file.pathExtension.isEmpty ? "mp4" : received.file.pathExtension
            let dst = FileManager.default.temporaryDirectory
                .appendingPathComponent("picked-\(UUID().uuidString).\(ext)")
            try FileManager.default.copyItem(at: received.file, to: dst)
            return Self(url: dst)
        }
    }
}

enum ChatSelection {
    case photo(Data)
    case movie(URL) // PickedMovieTransferable 创建的临时副本
}

@MainActor
struct ChatPickerBatch {
    private let target: HakoniwaModel.AttachmentTarget

    init(_ life: HakoniwaModel) {
        target = life.attachmentTarget
        life.noteNextDraftEdit()
    }

    func importSelection(_ count: Int, into life: HakoniwaModel,
                         load: @MainActor (Int) async -> ChatSelection?) async {
        guard life.canAttach(to: target) else { return }
        let upload = life.beginAttachmentUpload(to: target)
        defer { life.endAttachmentUpload(upload) }
        for index in 0..<count {
            guard life.canAttach(to: target) else { return }
            switch await load(index) {
            case .photo(let data):
                await life.attachImageData(data, to: target)
            case .movie(let copy):
                defer { try? FileManager.default.removeItem(at: copy) }
                await life.attachDocumentFile(url: copy, to: target)
            case nil:
                continue
            }
        }
    }
}

/// 极简悬浮输入胶囊：支持照片、拍照、文档文件导入、语音听写与流式插话/停止。
struct SpaceComposerBar: View {
    @Environment(HakoniwaModel.self) private var life
    @Environment(\.hkPalette) private var palette
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @Environment(\.scenePhase) private var scenePhase
    @ObservedObject private var dictation = VoiceDictationEngine.shared
    @FocusState private var draftFocused: Bool
    @State private var localDraft = ""
    @State private var dictationBaseDraft = ""
    @State private var lastAppliedDictationText = ""
    @State private var trackedThreadID: Int? = nil
    @State private var submitting = false
    @State private var pickedItems: [PhotosPickerItem] = []
    @State private var showCamera = false
    @State private var cameraCapture: ChatQuickCapture?
    @State private var showPhotosPicker = false
    @State private var showFileImporter = false
    @State private var clipboardHasImage = false
    @State private var clipboardChangeCount = 0

    @MainActor private static var handledClipboardChangeCount: Int?

    private var showClipboardImageChip: Bool {
        draftFocused
            && clipboardHasImage
            && clipboardChangeCount != Self.handledClipboardChangeCount
            && life.pendingAttachments.count < 4
            && !life.uploadingAttachment
    }

    private var hasInput: Bool {
        !localDraft.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty || !life.pendingAttachments.isEmpty
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 7) {
            if let scope = life.pendingScope {
                scopeChip(scope)
                if life.isCurrentThreadRunning && life.hasDeskDecisionDraft {
                    Text("请等这轮回复结束后再发，或移除事项后插话")
                        .hkFont(12.5)
                        .foregroundStyle(palette.inkSecondary)
                }
            }
            if showClipboardImageChip {
                clipboardImageChip
                    .transition(.move(edge: .bottom).combined(with: .opacity))
            }
            if life.owner {
                composerCapsule
            }
        }
        .padding(.horizontal, MuseChromeMetrics.tabBarHorizontalInset)
        .padding(.top, 4)
        .animation(reduceMotion ? nil : HakoniwaTheme.snappy, value: life.pendingScope)
        .animation(reduceMotion ? nil : HakoniwaTheme.snappy, value: showClipboardImageChip)
        .sensoryFeedback(.success, trigger: life.sentTick)
        .onAppear {
            trackedThreadID = life.currentThread?.id
            localDraft = life.draft
            refreshClipboardHint()
        }
        .onChange(of: draftFocused) { _, focused in
            if focused { refreshClipboardHint() }
        }
        .onChange(of: scenePhase) { _, phase in
            if phase == .active { refreshClipboardHint() }
        }
        .onReceive(NotificationCenter.default.publisher(for: UIPasteboard.changedNotification)) { _ in
            refreshClipboardHint()
        }
        .onDisappear {
            flushDraftToModel()
        }
        .onChange(of: life.currentThread?.id) { oldID, newID in
            if let oldID, life.draftsByThread[oldID] != localDraft {
                life.draftsByThread[oldID] = localDraft
            }
            trackedThreadID = newID
            localDraft = life.draft
        }
        .onChange(of: life.draft) { _, external in
            if localDraft != external {
                localDraft = external
            }
        }
        .photosPicker(isPresented: $showPhotosPicker, selection: $pickedItems, maxSelectionCount: 4, matching: .any(of: [.images, .videos]))
        .fileImporter(
            isPresented: $showFileImporter,
            allowedContentTypes: [.image, .audio, .movie, .pdf, .plainText, .commaSeparatedText, .json, .zip, .data],
            allowsMultipleSelection: false
        ) { result in
            if case let .success(urls) = result, let first = urls.first {
                Task { await life.attachDocumentFile(url: first) }
            }
        }
        .sheet(isPresented: $showCamera) {
            CameraCaptureSheet { image in
                let capture = cameraCapture
                cameraCapture = nil
                guard let data = image.jpegData(compressionQuality: 0.85) else { return }
                Task {
                    if let capture {
                        await capture.submit(data, to: life) {
                            await ReceiptWhiteboardOCR.recognizeLines(in: image)
                        }
                    } else {
                        await life.attachImageData(data, filename: "camera.jpg")
                    }
                }
            }
            .ignoresSafeArea()
        }
        .onChange(of: pickedItems) { _, items in
            guard !items.isEmpty else { return }
            let batch = ChatPickerBatch(life)
            pickedItems = []
            Task {
                await batch.importSelection(items.count, into: life) { index in
                    let item = items[index]
                    if item.supportedContentTypes.contains(where: { $0.conforms(to: .movie) }),
                       let movie = try? await item.loadTransferable(type: PickedMovieTransferable.self) {
                        return .movie(movie.url)
                    }
                    guard let data = try? await item.loadTransferable(type: Data.self) else { return nil }
                    return .photo(data)
                }
            }
        }
    }

    private func scopeChip(_ scope: ChatScopeContext) -> some View {
        HStack(spacing: 6) {
            Image(systemName: "link")
                .hkFont(11, .semibold)
                .foregroundStyle(palette.accentText)
            Text("带着「\(scope.label)」问她")
                .hkFont(12.5, .medium)
                .foregroundStyle(palette.inkSecondary)
                .lineLimit(1)
            Button {
                withAnimation(reduceMotion ? nil : HakoniwaTheme.snappy) {
                    life.pendingScope = nil
                }
            } label: {
                Image(systemName: "xmark")
                    .hkFont(10.5, .bold, maxScale: 1.35)
                    .foregroundStyle(palette.inkMuted)
                    .frame(width: 44, height: 44)
                    .contentShape(Rectangle())
            }
            .buttonStyle(HakoniwaPressStyle())
            .padding(.vertical, -8)
            .padding(.trailing, -8)
            .accessibilityLabel("去掉附带上下文")
        }
        .padding(.horizontal, 12)
        .padding(.vertical, 5)
        .spaceFloatingCapsule(prominence: 0.55)
    }

    private var clipboardImageChip: some View {
        HStack(spacing: 8) {
            Button {
                pasteClipboardImage()
            } label: {
                HStack(spacing: 6) {
                    Image(systemName: "doc.on.clipboard")
                        .hkFont(12, .semibold)
                        .foregroundStyle(palette.accentText)
                    Text("粘贴刚复制的图片")
                        .hkFont(12.5, .semibold)
                        .foregroundStyle(palette.inkPrimary)
                }
                .padding(.leading, 12)
                .padding(.vertical, 7)
                .contentShape(Rectangle())
            }
            .buttonStyle(HakoniwaPressStyle())

            Button {
                HibiHaptics.light()
                Self.handledClipboardChangeCount = clipboardChangeCount
                refreshClipboardHint()
            } label: {
                Image(systemName: "xmark")
                    .hkFont(10.5, .bold, maxScale: 1.35)
                    .foregroundStyle(palette.inkMuted)
                    .frame(width: 44, height: 44)
                    .contentShape(Rectangle())
            }
            .buttonStyle(HakoniwaPressStyle())
            .padding(.vertical, -8)
            .padding(.trailing, -4)
            .accessibilityLabel("忽略剪贴板图片")
        }
        .spaceFloatingCapsule(prominence: 0.60)
    }

    private func refreshClipboardHint() {
        let pb = UIPasteboard.general
        clipboardHasImage = pb.hasImages
        clipboardChangeCount = pb.changeCount
    }

    private func pasteClipboardImage() {
        HibiHaptics.light()
        let pb = UIPasteboard.general
        Self.handledClipboardChangeCount = pb.changeCount
        refreshClipboardHint()
        guard let image = pb.image, let data = image.jpegData(compressionQuality: 0.85) else { return }
        Task {
            await life.attachImageData(data, filename: "clipboard.jpg")
        }
    }

    private var composerCapsule: some View {
        VStack(alignment: .leading, spacing: 6) {
            if !life.pendingAttachments.isEmpty {
                ScrollView(.horizontal, showsIndicators: false) {
                    HStack(spacing: 8) {
                        ForEach(life.pendingAttachments) { item in
                            ZStack(alignment: .topTrailing) {
                                if let thumb = item.thumbnail {
                                    ZStack {
                                        Image(uiImage: thumb)
                                            .resizable()
                                            .scaledToFill()
                                            .frame(width: 56, height: 56)
                                            .clipShape(RoundedRectangle(cornerRadius: 16, style: .continuous))
                                            .overlay(
                                                RoundedRectangle(cornerRadius: 16, style: .continuous)
                                                    .strokeBorder(palette.divider, lineWidth: 0.75)
                                            )
                                        if item.mime.hasPrefix("video/") {
                                            Image(systemName: "play.fill")
                                                .font(.system(size: 11, weight: .bold))
                                                .foregroundStyle(.white)
                                                .frame(width: 22, height: 22)
                                                .background(Color.black.opacity(0.62), in: Circle())
                                        }
                                    }
                                } else {
                                    VStack(spacing: 3) {
                                        Image(systemName: item.mime.hasPrefix("audio/") ? "waveform" : (item.mime.hasPrefix("video/") ? "video.fill" : "doc.text"))
                                            .hkFont(16)
                                        Text(item.name)
                                            .hkFont(10)
                                            .lineLimit(1)
                                    }
                                    .foregroundStyle(palette.inkPrimary)
                                    .padding(6)
                                    .frame(width: 68, height: 56)
                                    .background(palette.surfaceMuted, in: RoundedRectangle(cornerRadius: 16, style: .continuous))
                                }
                                Button {
                                    withAnimation(reduceMotion ? nil : HakoniwaTheme.snappy) {
                                        life.removePendingAttachment(item.id)
                                    }
                                } label: {
                                    Image(systemName: "xmark")
                                        .hkFont(10, .bold)
                                        .foregroundStyle(Color.white)
                                        .frame(width: 20, height: 20)
                                        .background(HakoniwaTheme.warmBlack.opacity(0.86), in: Circle())
                                        .frame(width: 44, height: 44, alignment: .topTrailing)
                                        .contentShape(Rectangle())
                                }
                                .buttonStyle(.plain)
                                .offset(x: 6, y: -6)
                                .accessibilityLabel("去掉附件")
                            }
                        }
                    }
                    .padding(.top, 4)
                    .padding(.horizontal, 6)
                }
            }

            HStack(alignment: .bottom, spacing: 6) {
                // 统一轻量「+」附件与挡位菜单，彻底去掉廉价并排双图标
                Menu {
                    if clipboardHasImage {
                        Button {
                            pasteClipboardImage()
                        } label: {
                            Label("粘贴剪贴板图片", systemImage: "doc.on.clipboard")
                        }
                    }
                    Button {
                        hkDismissKeyboard()
                        showPhotosPicker = true
                    } label: {
                        Label("选照片或视频", systemImage: "photo.on.rectangle")
                    }
                    if UIImagePickerController.isSourceTypeAvailable(.camera) {
                        Button {
                            hkDismissKeyboard()
                            cameraCapture = nil
                            showCamera = true
                        } label: {
                            Label("拍照", systemImage: "camera")
                        }
                        Button {
                            hkDismissKeyboard()
                            guard let capture = ChatQuickCapture(life) else { return }
                            cameraCapture = capture
                            showCamera = true
                        } label: {
                            Label("拍纸片消化（信件/小票/白板）", systemImage: "doc.viewfinder")
                        }
                    }
                    Button {
                        hkDismissKeyboard()
                        showFileImporter = true
                    } label: {
                        Label("选文件或音频（PDF / MP3 / 视频 / 表格）", systemImage: "doc")
                    }
                } label: {
                    Group {
                        if life.uploadingAttachment {
                            ProgressView().tint(palette.inkPrimary)
                        } else {
                            Image(systemName: "plus")
                                .hkFont(18, .regular, maxScale: 1.35)
                                .foregroundStyle(palette.inkPrimary)
                        }
                    }
                    .frame(width: 40, height: 44)
                    .contentShape(Rectangle())
                }
                .accessibilityLabel("添加附件")

                let placeholder = life.isCurrentThreadRunning && !life.hasDeskDecisionDraft ? "补充一句插进去…" : "发消息"
                TextField(
                    placeholder,
                    text: Binding(get: { localDraft }, set: { value in
                        if value != localDraft { life.noteNextDraftEdit(editorText: value) }
                        localDraft = value
                    }),
                    prompt: Text(placeholder).foregroundColor(palette.isWallpaper ? .white.opacity(0.85) : palette.inkMuted),
                    axis: .vertical
                )
                .focused($draftFocused)
                .hkFont(15.5)
                .foregroundStyle(palette.inkPrimary)
                .lineLimit(1...5)
                .padding(.vertical, 11)

                trailingActionButtons
                    .animation(reduceMotion ? nil : .snappy(duration: 0.18, extraBounce: 0), value: hasInput)
                    .animation(reduceMotion ? nil : .snappy(duration: 0.18, extraBounce: 0), value: life.isCurrentThreadRunning)
            }
        }
        .padding(.horizontal, 8)
        .padding(.vertical, 4)
        .spaceComposerSurface()
        .spaceReadingCloud(palette.isWallpaper ? 0.55 : 0)
    }

    private func flushDraftToModel() {
        if life.draft != localDraft {
            life.draft = localDraft
        }
    }

    @ViewBuilder
    private var trailingActionButtons: some View {
        if life.isCurrentThreadRunning {
            HStack(spacing: 6) {
                if !life.hasDeskDecisionDraft && !localDraft.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                    Button {
                        guard !life.hasDeskDecisionDraft, !submitting, let turn = life.liveTurn, turn.assistantID > 0 else { return }
                        let submitted = localDraft
                        let epoch = life.authEpoch
                        submitting = true
                        localDraft = ""
                        life.draft = ""
                        Task {
                            defer { submitting = false }
                            guard life.authEpoch == epoch, !(await life.steerTurn(submitted, for: turn)),
                                  life.owner, life.authEpoch == epoch else { return }
                            if life.currentThread?.id == turn.threadID {
                                if localDraft.isEmpty && life.draft.isEmpty {
                                    localDraft = submitted
                                    life.draft = submitted
                                }
                            } else if life.draftsByThread[turn.threadID, default: ""].isEmpty {
                                life.draftsByThread[turn.threadID] = submitted
                            }
                        }
                    } label: {
                        Text("插一句")
                            .hkFont(13, .semibold)
                            .foregroundStyle(palette.accentInk)
                            .padding(.horizontal, 13)
                            .frame(minHeight: 34)
                            .background(palette.accent, in: Capsule())
                            .frame(minHeight: 42)
                            .contentShape(Rectangle())
                    }
                    .buttonStyle(HakoniwaPressStyle())
                    .disabled(submitting || (life.liveTurn?.assistantID ?? 0) <= 0)
                }
                Button {
                    life.stopTurn()
                } label: {
                    HStack(spacing: 4) {
                        Image(systemName: "stop.fill").hkFont(10)
                        Text("停下").hkFont(13, .medium)
                    }
                    .foregroundStyle(palette.inkPrimary)
                    .padding(.horizontal, 12)
                    .frame(minHeight: 34)
                    .background(palette.surfaceMuted, in: Capsule())
                    .frame(minHeight: 42)
                    .contentShape(Rectangle())
                }
                .buttonStyle(HakoniwaPressStyle())
            }
        } else if dictation.isListening {
            HStack(spacing: 6) {
                Button {
                    HibiHaptics.light()
                    let livePartial = dictation.partialText
                    dictation.cancelListening()
                    let restored = Self.resolveDictationCancel(
                        currentDraft: localDraft,
                        baseDraft: dictationBaseDraft,
                        lastApplied: lastAppliedDictationText,
                        livePartial: livePartial
                    )
                    localDraft = restored
                    life.draft = restored
                    dictationBaseDraft = ""
                    lastAppliedDictationText = ""
                } label: {
                    Text("取消")
                        .hkFont(13, .medium)
                        .foregroundStyle(palette.inkPrimary)
                        .padding(.horizontal, 12)
                        .frame(minHeight: 34)
                        .background(palette.surfaceMuted, in: Capsule())
                        .frame(minHeight: 42)
                        .contentShape(Rectangle())
                }
                .buttonStyle(HakoniwaPressStyle())
                .accessibilityLabel("取消语音口述")

                Button {
                    HibiHaptics.light()
                    let spoken = dictation.stopListening()
                    let resolved = Self.resolveDictationStop(
                        currentDraft: localDraft,
                        baseDraft: dictationBaseDraft,
                        lastApplied: lastAppliedDictationText,
                        finalSpoken: spoken
                    )
                    localDraft = resolved
                    life.draft = resolved
                    dictationBaseDraft = ""
                    lastAppliedDictationText = ""
                    if !resolved.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                        draftFocused = true
                    }
                } label: {
                    HStack(spacing: 4) {
                        Image(systemName: "waveform")
                            .hkFont(12.5, .bold)
                        Text("完成")
                            .hkFont(12.5, .semibold)
                    }
                    .foregroundStyle(palette.accentInk)
                    .padding(.horizontal, 13)
                    .frame(minHeight: 34)
                    .background(palette.accent, in: Capsule())
                    .frame(minHeight: 42)
                    .contentShape(Rectangle())
                }
                .buttonStyle(HakoniwaPressStyle())
                .accessibilityLabel("停录并回填输入框改字")
            }
        } else if !hasInput {
            // 干净无双层圆的语音键
            Button {
                HibiHaptics.light()
                let startTID = life.currentThread?.id
                let base = localDraft
                dictationBaseDraft = base
                lastAppliedDictationText = base
                Task {
                    await dictation.startListening { partial in
                        guard life.destination == .chat, life.currentThread?.id == startTID, dictation.isListening else { return }
                        guard !partial.isEmpty else { return }
                        // 用户手改过输入框文本时绝不粗暴覆盖
                        guard localDraft == lastAppliedDictationText else { return }
                        let merged = Self.mergeDictation(base: base, spoken: partial)
                        localDraft = merged
                        life.draft = merged
                        lastAppliedDictationText = merged
                    }
                }
            } label: {
                Image(systemName: "mic")
                    .hkFont(17, .medium, maxScale: 1.35)
                    .foregroundStyle(palette.inkPrimary)
                    .frame(width: 44, height: 44)
                    .contentShape(Rectangle())
            }
            .buttonStyle(HakoniwaPressStyle(scale: 0.92))
            .accessibilityLabel("按一下说话")
        } else {
            // 按用户拍板：点发送后保持键盘不收，方便连发；加瞬时防连点锁
            Button {
                guard !submitting else { return }
                submitting = true
                HibiHaptics.light()
                life.draft = localDraft
                // 点击后才收到正在回复的状态时，保留未发事项；正常发送由模型清稿。
                if !life.hasDeskDecisionDraft { localDraft = "" }
                Task {
                    await life.sendMessageOrSteer()
                    submitting = false
                }
            } label: {
                Image(systemName: "arrow.up")
                    .hkFont(15, .bold, maxScale: 1.35)
                    .foregroundStyle(palette.inkButtonText)
                    .frame(width: 34, height: 34)
                    .background(palette.inkButtonFill, in: Circle())
                    .frame(width: 44, height: 44)
                    .contentShape(Rectangle())
            }
            .buttonStyle(HakoniwaPressStyle(scale: 0.90))
            .disabled(life.uploadingAttachment || submitting)
            .accessibilityLabel("发送")
        }
    }

    static func mergeDictation(base: String, spoken: String) -> String {
        let b = base.trimmingCharacters(in: .whitespacesAndNewlines)
        let s = spoken.trimmingCharacters(in: .whitespacesAndNewlines)
        if s.isEmpty { return b }
        if b.isEmpty { return s }
        return "\(b) \(s)"
    }

    static func resolveDictationCancel(
        currentDraft: String,
        baseDraft: String,
        lastApplied: String,
        livePartial: String
    ) -> String {
        if currentDraft == lastApplied {
            return baseDraft
        }
        if lastApplied.isEmpty && currentDraft == livePartial {
            return baseDraft
        }
        return currentDraft
    }

    static func resolveDictationStop(
        currentDraft: String,
        baseDraft: String,
        lastApplied: String,
        finalSpoken: String
    ) -> String {
        let cleanSpoken = finalSpoken.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !cleanSpoken.isEmpty else { return currentDraft }
        if currentDraft == lastApplied || currentDraft.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
            return mergeDictation(base: baseDraft, spoken: cleanSpoken)
        }
        return currentDraft
    }
}

// 自动消化是对一张图的委托，不是授权发送稍后恰好在编辑的消息。
@MainActor
struct ChatQuickCapture {
    private let access: HakoniwaModel.DeskAccess
    private let target: HakoniwaModel.AttachmentTarget
    private let revision: Int
    private let sent: Int

    init?(_ life: HakoniwaModel) {
        guard life.owner, life.currentThread != nil, life.client != nil else { return nil }
        guard life.draft.isEmpty, !life.hasLocalComposerText, life.pendingScope == nil,
              life.pendingAttachments.isEmpty, !life.uploadingAttachment, !life.isCurrentThreadRunning else {
            life.showNotice("请先处理当前对话里的内容，这次没有自动发送")
            return nil
        }
        access = life.deskAccess
        target = life.attachmentTarget
        revision = life.composerEditGeneration
        sent = life.sentTick
    }

    func submit(_ data: Data, to life: HakoniwaModel, paperLines: (@MainActor () async -> [String])? = nil) async {
        @MainActor func accepts() -> Bool {
            life.deskAccess == access && life.attachmentTarget == target &&
                life.composerEditGeneration == revision && life.sentTick == sent &&
                !life.isCurrentThreadRunning && !life.uploadingAttachment && life.pendingScope == nil &&
                !life.hasLocalComposerText && life.draft.isEmpty && life.pendingAttachments.isEmpty
        }
        let name = paperLines == nil ? "screenshot.jpg" : "paper-digest.jpg"
        guard accepts(), let file = await life.attachImageData(data, filename: name, addToDraft: false),
              !file.id.isEmpty, accepts() else { return }
        var prompt = "看看我刚截的这张图"
        if let paperLines {
            let lines = await paperLines()
            guard accepts() else { return }
            let preview = lines.prefix(18).joined(separator: "\n")
            prompt = lines.isEmpty ? "帮我消化这张纸片（提炼截止日、待办或账目要点）。"
                : "帮我消化这张纸片（日文信件提炼截止日与待办，小票记账，白板整理要点）：\n\(preview)"
        }
        life.pendingAttachments = [file]
        life.draft = prompt
        await life.sendInThread()
    }
}

struct CameraCaptureSheet: UIViewControllerRepresentable {
    var onImage: (UIImage) -> Void
    @Environment(\.dismiss) private var dismiss

    func makeCoordinator() -> Coordinator { Coordinator(onImage: onImage, dismiss: dismiss) }

    func makeUIViewController(context: Context) -> UIImagePickerController {
        let picker = UIImagePickerController()
        picker.sourceType = .camera
        picker.delegate = context.coordinator
        return picker
    }

    func updateUIViewController(_ uiViewController: UIImagePickerController, context: Context) {}

    final class Coordinator: NSObject, UINavigationControllerDelegate, UIImagePickerControllerDelegate {
        let onImage: (UIImage) -> Void
        let dismiss: DismissAction
        init(onImage: @escaping (UIImage) -> Void, dismiss: DismissAction) {
            self.onImage = onImage
            self.dismiss = dismiss
        }
        func imagePickerController(_ picker: UIImagePickerController, didFinishPickingMediaWithInfo info: [UIImagePickerController.InfoKey: Any]) {
            if let img = info[.originalImage] as? UIImage { onImage(img) }
            dismiss()
        }
        func imagePickerControllerDidCancel(_ picker: UIImagePickerController) { dismiss() }
    }
}

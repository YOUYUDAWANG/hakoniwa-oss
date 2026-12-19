import AVFoundation
import PDFKit
import SwiftUI
import UIKit

struct ComicBubbleLookupPayload: Identifiable, Hashable {
    let id = UUID()
    let matchedWord: String
    let lookupSlice: String
    let fullSentence: String
    let entry: BookLookupEntry?
    let pageLabel: String
}

/// 透传空白区域点击给底层翻页/缩放容器，仅拦截命中文字气泡按钮的触控。
final class ComicBubbleOverlayPassthroughView: UIView {
    override func hitTest(_ point: CGPoint, with event: UIEvent?) -> UIView? {
        let hitView = super.hitTest(point, with: event)
        return hitView === self ? nil : hitView
    }
}

final class ComicBubbleOverlayButton: UIButton {
    struct LookupHit {
        let text: String
        let localRect: CGRect
        let localRects: [CGRect]
    }

    struct LookupPayload {
        let matchedWord: String
        let lookupSlice: String
        let contextText: String
        let entry: BookLookupEntry?
        let localRect: CGRect
        let localRects: [CGRect]
    }

    private struct LocalCharHit {
        let text: String
        let rect: CGRect
    }

    var overlayText: String = ""
    var languageHint: String = "ja"
    var showHintOutline: Bool = false {
        didSet { updateAppearance(active: isActiveSelection) }
    }

    private var isActiveSelection = false
    private var localCharHits: [LocalCharHit] = []
    private var renderedSegmentLabels: [UILabel] = []

    func apply(overlay: ComicTextRecognizer.ParagraphOverlay, language: String, showHintOutline: Bool) {
        overlayText = overlay.text
        languageHint = language
        self.showHintOutline = showHintOutline
        frame = overlay.rect
        layer.cornerRadius = 6
        clipsToBounds = true
        configureLabelsAndHits(for: overlay)
        setOverlayVisible(false)
    }

    func setOverlayVisible(_ visible: Bool) {
        isActiveSelection = visible
        updateAppearance(active: visible)
    }

    private func updateAppearance(active: Bool) {
        if active {
            backgroundColor = UIColor(red: 0.90, green: 0.66, blue: 0.30, alpha: 0.24)
            layer.borderColor = UIColor(red: 0.90, green: 0.66, blue: 0.30, alpha: 0.95).cgColor
            layer.borderWidth = 1.5
            renderedSegmentLabels.forEach { $0.textColor = .clear }
        } else if showHintOutline {
            backgroundColor = UIColor(red: 0.90, green: 0.66, blue: 0.30, alpha: 0.08)
            layer.borderColor = UIColor(red: 0.90, green: 0.66, blue: 0.30, alpha: 0.42).cgColor
            layer.borderWidth = 1.0
            renderedSegmentLabels.forEach { $0.textColor = .clear }
        } else {
            backgroundColor = .clear
            layer.borderColor = UIColor.clear.cgColor
            layer.borderWidth = 0
            renderedSegmentLabels.forEach { $0.textColor = .clear }
        }
    }

    func lookupPayload(at localPoint: CGPoint) -> LookupPayload? {
        let hit: LocalCharHit?
        let index: Int
        if let exact = localCharHits.firstIndex(where: { $0.rect.contains(localPoint) }) {
            index = exact
            hit = localCharHits[exact]
        } else if let nearest = localCharHits.enumerated().min(by: {
            hypot($0.element.rect.midX - localPoint.x, $0.element.rect.midY - localPoint.y)
            < hypot($1.element.rect.midX - localPoint.x, $1.element.rect.midY - localPoint.y)
        }) {
            index = nearest.offset
            hit = nearest.element
        } else {
            return nil
        }
        guard let hit else { return nil }

        let lookup = BookOfflineDictionary.shared.lookupPrefix(in: hit.text, lang: languageHint)
        let matched = lookup.matched.isEmpty ? String(hit.text.prefix(1)) : lookup.matched
        let matchLen = max(1, min(matched.count, localCharHits.count - index))
        let rects = Array(localCharHits[index..<(index + matchLen)].map(\.rect))
        return LookupPayload(
            matchedWord: matched,
            lookupSlice: hit.text,
            contextText: overlayText,
            entry: lookup.entry,
            localRect: hit.rect,
            localRects: rects
        )
    }

    private func configureLabelsAndHits(for overlay: ComicTextRecognizer.ParagraphOverlay) {
        renderedSegmentLabels.forEach { $0.removeFromSuperview() }
        renderedSegmentLabels.removeAll()
        localCharHits.removeAll()

        for segment in overlay.segments {
            let localRect = CGRect(
                x: segment.rect.minX - overlay.rect.minX,
                y: segment.rect.minY - overlay.rect.minY,
                width: segment.rect.width,
                height: segment.rect.height
            ).intersection(bounds)
            guard localRect.width > 3, localRect.height > 3 else { continue }

            let text = segment.text.trimmingCharacters(in: .whitespacesAndNewlines)
            guard !text.isEmpty else { continue }

            let isVertical = localRect.height > localRect.width * 1.2
            let displayText = isVertical ? text.map(String.init).joined(separator: "\n") : text
            let glyphCount = max(text.count, 1)
            let fontSize: CGFloat = isVertical
                ? max(8, min(localRect.width * 0.72, localRect.height / CGFloat(glyphCount) * 0.88))
                : max(8, min(localRect.height * 0.72, 24))

            let horizontalPadding: CGFloat = isVertical ? 0 : 4
            let verticalPadding: CGFloat = 4
            let labelFrame = localRect.insetBy(dx: -horizontalPadding, dy: -verticalPadding).intersection(bounds)
            guard labelFrame.width > 2, labelFrame.height > 2 else { continue }

            let label = UILabel(frame: labelFrame)
            label.isUserInteractionEnabled = false
            label.backgroundColor = .clear
            label.font = .systemFont(ofSize: fontSize, weight: .regular)
            label.numberOfLines = 0
            label.lineBreakMode = .byCharWrapping
            label.textAlignment = isVertical ? .center : .left
            label.text = displayText
            label.textColor = .clear
            addSubview(label)
            renderedSegmentLabels.append(label)
            localCharHits.append(contentsOf: renderedCharHits(in: label, displayText: displayText, sourceHits: segment.charHits))
        }
    }

    private func renderedCharHits(
        in label: UILabel,
        displayText: String,
        sourceHits: [ComicTextRecognizer.ParagraphOverlay.CharHit]
    ) -> [LocalCharHit] {
        guard let font = label.font, !displayText.isEmpty else { return [] }
        let paragraph = NSMutableParagraphStyle()
        paragraph.alignment = label.textAlignment
        paragraph.lineBreakMode = label.lineBreakMode

        let storage = NSTextStorage(string: displayText, attributes: [.font: font, .paragraphStyle: paragraph])
        let layoutManager = NSLayoutManager()
        storage.addLayoutManager(layoutManager)
        let container = NSTextContainer(size: label.bounds.size)
        container.lineFragmentPadding = 0
        container.maximumNumberOfLines = label.numberOfLines
        container.lineBreakMode = label.lineBreakMode
        layoutManager.addTextContainer(container)
        layoutManager.ensureLayout(for: container)

        let nsDisplay = displayText as NSString
        var sourceIndex = 0
        var hits: [LocalCharHit] = []
        for displayIndex in 0..<nsDisplay.length {
            if sourceIndex >= sourceHits.count { break }
            let ch = nsDisplay.substring(with: NSRange(location: displayIndex, length: 1))
            if ch == "\n" || ch == "\r" { continue }
            let glyphRange = layoutManager.glyphRange(forCharacterRange: NSRange(location: displayIndex, length: 1), actualCharacterRange: nil)
            var rect = layoutManager.boundingRect(forGlyphRange: glyphRange, in: container)
            if rect.isNull || rect.isEmpty { continue }
            rect.origin.x += label.frame.minX
            rect.origin.y += label.frame.minY
            rect = rect.insetBy(dx: -2, dy: -2).intersection(bounds)
            guard rect.width > 0, rect.height > 0 else { continue }
            hits.append(LocalCharHit(text: sourceHits[sourceIndex].text, rect: rect))
            sourceIndex += 1
        }
        return hits
    }
}

enum ComicBubbleOverlayInteractionMode: Equatable {
    case none
    case singleTap
    case longPress
}

@MainActor
final class ComicBubbleOverlayController: NSObject {
    weak var containerView: UIView?
    var onLookup: ((ComicBubbleLookupPayload) -> Void)?
    var pageLabel: String = ""
    var languageHint: String = "ja"
    var interactionMode: ComicBubbleOverlayInteractionMode = .longPress
    var showHintOutlines: Bool = false {
        didSet {
            guard let containerView else { return }
            for case let btn as ComicBubbleOverlayButton in containerView.subviews {
                btn.showHintOutline = showHintOutlines
            }
        }
    }

    private weak var activeButton: ComicBubbleOverlayButton?

    func render(overlays: [ComicTextRecognizer.ParagraphOverlay]) {
        clear()
        guard let containerView else { return }
        for overlay in overlays {
            let button = ComicBubbleOverlayButton(type: .system)
            button.apply(overlay: overlay, language: languageHint, showHintOutline: showHintOutlines)
            applyInteractionMode(to: button)
            containerView.addSubview(button)
        }
    }

    func clear() {
        guard let containerView else {
            activeButton = nil
            return
        }
        for case let overlay as ComicBubbleOverlayButton in containerView.subviews {
            overlay.removeFromSuperview()
        }
        activeButton = nil
    }

    func lookupPayload(at pointInContainer: CGPoint) -> ComicBubbleLookupPayload? {
        guard let button = overlayButton(at: pointInContainer) else {
            setActiveButton(nil)
            return nil
        }
        setActiveButton(button)
        let localPoint = containerView?.convert(pointInContainer, to: button) ?? CGPoint(x: button.bounds.midX, y: button.bounds.midY)
        guard let payload = button.lookupPayload(at: localPoint) else { return nil }
        return ComicBubbleLookupPayload(
            matchedWord: payload.matchedWord,
            lookupSlice: payload.lookupSlice,
            fullSentence: payload.contextText,
            entry: payload.entry,
            pageLabel: pageLabel
        )
    }

    @discardableResult
    func dismissActive() -> Bool {
        guard activeButton != nil else { return false }
        setActiveButton(nil)
        return true
    }

    private func setActiveButton(_ button: ComicBubbleOverlayButton?) {
        activeButton = button
        guard let containerView else { return }
        for case let overlay as ComicBubbleOverlayButton in containerView.subviews {
            overlay.setOverlayVisible(overlay === button)
        }
        if let button {
            containerView.bringSubviewToFront(button)
        }
    }

    private func overlayButton(at point: CGPoint) -> ComicBubbleOverlayButton? {
        guard let containerView else { return nil }
        for subview in containerView.subviews.reversed() {
            guard let button = subview as? ComicBubbleOverlayButton else { continue }
            let local = containerView.convert(point, to: button)
            if button.bounds.contains(local) { return button }
        }
        return nil
    }

    private func applyInteractionMode(to button: ComicBubbleOverlayButton) {
        button.removeTarget(nil, action: nil, for: .allEvents)
        button.gestureRecognizers?.forEach { button.removeGestureRecognizer($0) }

        switch interactionMode {
        case .singleTap:
            button.addTarget(self, action: #selector(handleTouchDown(_:)), for: .touchDown)
            button.addTarget(self, action: #selector(handleTouchDown(_:)), for: .touchDragEnter)
            button.addTarget(self, action: #selector(handleTouchCancel(_:)), for: .touchUpOutside)
            button.addTarget(self, action: #selector(handleTouchCancel(_:)), for: .touchCancel)
            button.addTarget(self, action: #selector(handleTouchCancel(_:)), for: .touchDragExit)
            button.addTarget(self, action: #selector(handleTouchUpInside(_:for:)), for: .touchUpInside)
        case .longPress:
            let lp = UILongPressGestureRecognizer(target: self, action: #selector(handleLongPress(_:)))
            lp.minimumPressDuration = 0.28
            lp.allowableMovement = 44
            lp.cancelsTouchesInView = true
            button.addGestureRecognizer(lp)
        case .none:
            button.isUserInteractionEnabled = false
        }
    }

    @objc private func handleTouchDown(_ sender: ComicBubbleOverlayButton) {
        setActiveButton(sender)
    }

    @objc private func handleTouchCancel(_ sender: ComicBubbleOverlayButton) {
        if activeButton === sender { setActiveButton(nil) }
    }

    @objc private func handleTouchUpInside(_ sender: ComicBubbleOverlayButton, for event: UIEvent) {
        let pt = (event.touches(for: sender)?.first ?? event.allTouches?.first)?.location(in: sender)
            ?? CGPoint(x: sender.bounds.midX, y: sender.bounds.midY)
        performLookup(sender: sender, pointInButton: pt)
    }

    @objc private func handleLongPress(_ gr: UILongPressGestureRecognizer) {
        guard let sender = gr.view as? ComicBubbleOverlayButton else { return }
        let pt = gr.location(in: sender)
        switch gr.state {
        case .began, .changed:
            setActiveButton(sender)
        case .ended:
            performLookup(sender: sender, pointInButton: pt)
        default:
            if activeButton === sender { setActiveButton(nil) }
        }
    }

    private func performLookup(sender: ComicBubbleOverlayButton, pointInButton: CGPoint) {
        HibiHaptics.light()
        setActiveButton(sender)
        guard let payload = sender.lookupPayload(at: pointInButton) else { return }
        onLookup?(ComicBubbleLookupPayload(
            matchedWord: payload.matchedWord,
            lookupSlice: payload.lookupSlice,
            fullSentence: payload.contextText,
            entry: payload.entry,
            pageLabel: pageLabel
        ))
    }
}

// MARK: - 气泡/扫描页词条与台词精解面板

struct ComicBubbleExplainSheet: View {
    @Environment(ShuxiModel.self) private var life
    @Environment(\.hkPalette) private var palette
    @Environment(\.dismiss) private var dismiss

    let bookId: Int
    let payload: ComicBubbleLookupPayload
    let onAskNijika: (String) -> Void

    @State private var audioPlayer: AVAudioPlayer?
    @State private var speaking = false
    @State private var copied = false
    @State private var ttsError = ""
    @State private var showSystemDict = false
    @State private var dictMgr = BookOfflineDictionaryManager.shared

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(alignment: .leading, spacing: 18) {
                    wordSection
                    sentenceSection
                    actionButtons
                    if !ttsError.isEmpty {
                        Text(ttsError)
                            .hkFont(12.5)
                            .foregroundStyle(palette.inkMuted)
                    }
                }
                .padding(20)
            }
            .background(palette.canvas.ignoresSafeArea())
            .navigationTitle(payload.pageLabel.isEmpty ? "识字查词" : "识字 · \(payload.pageLabel)")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("关闭") { dismiss() }
                }
            }
            .sheet(isPresented: $showSystemDict) {
                SystemDictionarySheet(term: payload.matchedWord)
            }
        }
        .onDisappear { audioPlayer?.stop() }
        .presentationDetents([.medium, .large])
        .presentationDragIndicator(.visible)
    }

    private var wordSection: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack(alignment: .firstTextBaseline, spacing: 8) {
                Text(payload.matchedWord)
                    .font(.system(size: 26, weight: .bold))
                    .foregroundStyle(palette.inkPrimary)
                if let reading = payload.entry?.reading, !reading.isEmpty {
                    Text(reading)
                        .hkFont(15)
                        .foregroundStyle(palette.inkSecondary)
                }
                Spacer(minLength: 4)
                if let jlpt = payload.entry?.jlpt, !jlpt.isEmpty {
                    Text(jlpt)
                        .hkFont(11.5, .semibold, mono: true)
                        .foregroundStyle(palette.inkPrimary)
                        .padding(.horizontal, 8)
                        .frame(height: 22)
                        .background(palette.surfaceMuted, in: Capsule())
                }
                if let pos = payload.entry?.pos, !pos.isEmpty {
                    Text(pos)
                        .hkFont(11.5)
                        .foregroundStyle(palette.inkMuted)
                }
            }

            if let entry = payload.entry {
                if !entry.l1.isEmpty {
                    Text(entry.l1)
                        .hkFont(15.5, .medium)
                        .foregroundStyle(palette.inkPrimary)
                        .lineSpacing(3)
                }
                let extra = entry.senses.filter { $0 != entry.l1 }.prefix(4)
                if !extra.isEmpty {
                    Text(extra.joined(separator: " · "))
                        .hkFont(13.5)
                        .foregroundStyle(palette.inkSecondary)
                        .lineSpacing(3)
                }
                if !entry.l2.isEmpty {
                    Text(entry.l2)
                        .hkFont(13)
                        .foregroundStyle(palette.inkSecondary)
                        .padding(12)
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .background(palette.surfaceMuted.opacity(0.65), in: RoundedRectangle(cornerRadius: 12, style: .continuous))
                }
                // 命中离线简释时仍保留苹果自带系统词典（大辞林/牛津），方便深查
                Button {
                    HibiHaptics.light()
                    showSystemDict = true
                } label: {
                    Label("查看系统词典（大辞林 / 牛津）", systemImage: "book")
                        .hkFont(12.5, .medium)
                        .foregroundStyle(palette.inkSecondary)
                        .padding(.horizontal, 11)
                        .frame(height: 30)
                        .background(palette.surfaceMuted, in: Capsule())
                }
                .buttonStyle(.plain)
            } else {
                VStack(alignment: .leading, spacing: 10) {
                    Text(dictMgr.isInstalled ? "离线词典未收录该切片，可点下方调用系统词典或让小夏结合语境解释。" : "下载离线三语词典后可离线秒查 515k 日/英/中词条。")
                        .hkFont(13.5)
                        .foregroundStyle(palette.inkSecondary)
                    HStack(spacing: 8) {
                        Button("系统词典") { showSystemDict = true }
                            .hkFont(13, .semibold)
                            .foregroundStyle(palette.inkButtonText)
                            .padding(.horizontal, 14)
                            .frame(height: 32)
                            .background(palette.inkButtonFill, in: Capsule())
                            .buttonStyle(.plain)

                        if !dictMgr.isInstalled, let client = life.client {
                            Button {
                                Task { await dictMgr.download(client: client) }
                            } label: {
                                if dictMgr.downloading {
                                    ProgressView().controlSize(.mini).padding(.horizontal, 12)
                                } else {
                                    Text("下载离线词典")
                                        .hkFont(13, .medium)
                                        .foregroundStyle(palette.inkPrimary)
                                        .padding(.horizontal, 12)
                                        .frame(height: 32)
                                        .background(palette.surfaceMuted, in: Capsule())
                                }
                            }
                            .buttonStyle(.plain)
                            .disabled(dictMgr.downloading)
                        }
                    }
                }
            }
        }
    }

    private var sentenceSection: some View {
        VStack(alignment: .leading, spacing: 6) {
            Text("识别气泡 / 段落")
                .hkFont(12, .semibold)
                .foregroundStyle(palette.inkMuted)
            Text(payload.fullSentence)
                .hkFont(15.5)
                .foregroundStyle(palette.inkPrimary)
                .lineSpacing(5)
                .textSelection(.enabled)
                .padding(14)
                .frame(maxWidth: .infinity, alignment: .leading)
                .background(palette.surfaceMuted.opacity(0.65), in: RoundedRectangle(cornerRadius: 14, style: .continuous))
        }
    }

    private var actionButtons: some View {
        HStack(spacing: 8) {
            Button {
                speakBubble()
            } label: {
                HStack(spacing: 5) {
                    if speaking {
                        ProgressView().controlSize(.mini).tint(palette.inkButtonText)
                    } else {
                        Image(systemName: "speaker.wave.2.fill").font(.system(size: 12.5))
                    }
                    Text("朗读台词").hkFont(13.5, .semibold)
                }
                .foregroundStyle(palette.inkButtonText)
                .padding(.horizontal, 14)
                .frame(height: 38)
                .background(palette.inkButtonFill, in: Capsule())
            }
            .buttonStyle(.plain)
            .disabled(speaking)

            Button {
                let sent = payload.fullSentence
                dismiss()
                DispatchQueue.main.asyncAfter(deadline: .now() + 0.15) {
                    onAskNijika(sent)
                }
            } label: {
                Label("问小夏", systemImage: "bubble.left.and.text.bubble.right")
                    .hkFont(13.5, .semibold)
                    .foregroundStyle(palette.inkPrimary)
                    .padding(.horizontal, 14)
                    .frame(height: 38)
                    .background(palette.surfaceMuted, in: Capsule())
            }
            .buttonStyle(.plain)

            Button {
                UIPasteboard.general.string = payload.fullSentence
                HibiHaptics.success()
                copied = true
            } label: {
                Image(systemName: copied ? "checkmark" : "doc.on.doc")
                    .font(.system(size: 13.5, weight: .medium))
                    .foregroundStyle(palette.inkSecondary)
                    .frame(width: 38, height: 38)
                    .background(palette.surfaceMuted, in: Circle())
            }
            .buttonStyle(.plain)
            .accessibilityLabel("复制整句")
        }
    }

    private func speakBubble() {
        HibiHaptics.light()
        if let existing = audioPlayer, existing.isPlaying {
            existing.stop()
            audioPlayer = nil
            speaking = false
            return
        }
        ttsError = ""
        speaking = true
        let player = life.books.ttsPlayer
        if player.isPlaying { player.pause() }
        let text = payload.fullSentence
        let model = player.model.isEmpty ? "s3-pro-free" : player.model
        let voice = player.voiceId
        Task {
            do {
                let data = try await life.synthesizeBookTTS(
                    bookId: max(1, bookId),
                    text: text,
                    model: model,
                    referenceId: voice
                )
                let session = AVAudioSession.sharedInstance()
                try? session.setCategory(.playback, mode: .spokenAudio)
                try? session.setActive(true)
                let av = try AVAudioPlayer(data: data)
                av.prepareToPlay()
                audioPlayer = av
                av.play()
                let waitSecs = max(0.3, av.duration + 0.1)
                try? await Task.sleep(for: .seconds(waitSecs))
                if audioPlayer === av {
                    speaking = false
                    audioPlayer = nil
                }
            } catch {
                speaking = false
                ttsError = "朗读暂时不可用：\(error.localizedDescription)"
            }
        }
    }
}

// MARK: - 扫描版 PDF 页内 OCR 识字查词与整页转朗读工作台

struct ScannedPageOCRInspectorSheet: View {
    @Environment(ShuxiModel.self) private var life
    @Environment(\.dismiss) private var dismiss

    let book: LibraryBook
    let pdfPage: PDFPage
    let pageNumber: Int
    let onSpeakLines: ([String]) -> Void
    let onAskNijika: (String) -> Void

    @State private var renderedImage: UIImage?
    @State private var analyzing = true
    @State private var recognizer = ComicTextRecognizer()
    @State private var overlays: [ComicTextRecognizer.ParagraphOverlay] = []
    @State private var detectedLines: [String] = []
    @State private var lookupPayload: ComicBubbleLookupPayload?
    @State private var imageBoundsSize: CGSize = .zero

    var body: some View {
        NavigationStack {
            ZStack {
                Color(red: 0.071, green: 0.067, blue: 0.063).ignoresSafeArea()
                if let img = renderedImage {
                    ScannedOCRImageCanvas(
                        image: img,
                        overlays: overlays,
                        languageHint: book.language.isEmpty ? "ja" : book.language,
                        pageLabel: "第 \(pageNumber) 页",
                        onImageSizeReady: { sz in
                            if imageBoundsSize != sz {
                                imageBoundsSize = sz
                            }
                        },
                        onLookup: { payload in lookupPayload = payload }
                    )
                } else {
                    ProgressView("正在渲染扫描页…").tint(.white)
                }
            }
            .overlay(alignment: .bottom) {
                HStack(spacing: 8) {
                    if analyzing {
                        ProgressView().controlSize(.mini).tint(.white)
                        Text("正在识别页内文字…").font(.caption).foregroundStyle(.white.opacity(0.85))
                    } else if detectedLines.isEmpty {
                        Text("这一页没有识别到清晰文字").font(.caption).foregroundStyle(.white.opacity(0.75))
                    } else {
                        Text("轻点琥珀框即可查词，共 \(detectedLines.count) 处").font(.caption).foregroundStyle(.white.opacity(0.85))
                    }
                }
                .padding(.horizontal, 14)
                .frame(height: 36)
                .background(.ultraThinMaterial, in: Capsule())
                .padding(.bottom, 16)
            }
            .navigationTitle("第 \(pageNumber) 页识字")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("关闭") { dismiss() }
                }
                if !detectedLines.isEmpty {
                    ToolbarItem(placement: .topBarTrailing) {
                        Button("朗读整页") {
                            let lines = detectedLines
                            dismiss()
                            DispatchQueue.main.asyncAfter(deadline: .now() + 0.15) {
                                onSpeakLines(lines)
                            }
                        }
                        .font(.subheadline.weight(.semibold))
                    }
                }
            }
            .sheet(item: $lookupPayload) { payload in
                ComicBubbleExplainSheet(
                    bookId: book.id,
                    payload: payload,
                    onAskNijika: { quote in
                        dismiss()
                        DispatchQueue.main.asyncAfter(deadline: .now() + 0.2) {
                            onAskNijika(quote)
                        }
                    }
                )
                .environment(life)
            }
            .task { await runOCR() }
            .onChange(of: imageBoundsSize) { _, newSize in
                guard newSize.width > 10, let img = renderedImage, !recognizer.cachedClusters.isEmpty else { return }
                let built = recognizer.paragraphOverlays(in: newSize, imageSize: img.size)
                overlays = built
            }
        }
        .preferredColorScheme(.dark)
    }

    private func runOCR() async {
        analyzing = true
        defer { analyzing = false }
        let pageRef = pdfPage
        let img = await Task.detached(priority: .userInitiated) {
            let box = pageRef.bounds(for: .mediaBox)
            guard box.width > 1, box.height > 1 else { return UIImage() }
            let scale = min(2.2, 1800 / max(box.width, box.height))
            let sz = CGSize(width: round(box.width * scale), height: round(box.height * scale))
            return UIGraphicsImageRenderer(size: sz).image { ctx in
                UIColor.white.setFill()
                ctx.fill(CGRect(origin: .zero, size: sz))
                ctx.cgContext.translateBy(x: 0, y: sz.height)
                ctx.cgContext.scaleBy(x: scale, y: -scale)
                ctx.cgContext.translateBy(x: -box.minX, y: -box.minY)
                pageRef.draw(with: .mediaBox, to: ctx.cgContext)
            }
        }.value
        guard img.size.width > 2 else { return }
        renderedImage = img
        let rec = ComicTextRecognizer()
        await rec.analyze(img, language: book.language.isEmpty ? nil : book.language)
        recognizer = rec
        let canvas = imageBoundsSize.width > 10 ? imageBoundsSize : CGSize(width: UIScreen.main.bounds.width, height: UIScreen.main.bounds.height * 0.78)
        let built = rec.paragraphOverlays(in: canvas, imageSize: img.size)
        overlays = built
        detectedLines = built.map(\.text)
    }
}

private struct ScannedOCRImageCanvas: UIViewRepresentable {
    let image: UIImage
    let overlays: [ComicTextRecognizer.ParagraphOverlay]
    let languageHint: String
    let pageLabel: String
    let onImageSizeReady: (CGSize) -> Void
    let onLookup: (ComicBubbleLookupPayload) -> Void

    func makeCoordinator() -> Coordinator { Coordinator(onLookup: onLookup) }

    func makeUIView(context: Context) -> UIScrollView {
        let scroll = UIScrollView()
        scroll.minimumZoomScale = 1.0
        scroll.maximumZoomScale = 4.0
        scroll.bouncesZoom = true
        scroll.delegate = context.coordinator

        let iv = UIImageView(image: image)
        iv.contentMode = .scaleAspectFit
        iv.isUserInteractionEnabled = true
        iv.translatesAutoresizingMaskIntoConstraints = false
        scroll.addSubview(iv)
        NSLayoutConstraint.activate([
            iv.widthAnchor.constraint(equalTo: scroll.frameLayoutGuide.widthAnchor),
            iv.heightAnchor.constraint(equalTo: scroll.frameLayoutGuide.heightAnchor),
            iv.leadingAnchor.constraint(equalTo: scroll.contentLayoutGuide.leadingAnchor),
            iv.trailingAnchor.constraint(equalTo: scroll.contentLayoutGuide.trailingAnchor),
            iv.topAnchor.constraint(equalTo: scroll.contentLayoutGuide.topAnchor),
            iv.bottomAnchor.constraint(equalTo: scroll.contentLayoutGuide.bottomAnchor),
        ])

        let pass = ComicBubbleOverlayPassthroughView()
        pass.translatesAutoresizingMaskIntoConstraints = false
        iv.addSubview(pass)
        NSLayoutConstraint.activate([
            pass.leadingAnchor.constraint(equalTo: iv.leadingAnchor),
            pass.trailingAnchor.constraint(equalTo: iv.trailingAnchor),
            pass.topAnchor.constraint(equalTo: iv.topAnchor),
            pass.bottomAnchor.constraint(equalTo: iv.bottomAnchor),
        ])

        context.coordinator.imageView = iv
        context.coordinator.overlayCtrl.containerView = pass
        context.coordinator.overlayCtrl.interactionMode = .singleTap
        context.coordinator.overlayCtrl.showHintOutlines = true
        context.coordinator.overlayCtrl.languageHint = languageHint
        context.coordinator.overlayCtrl.pageLabel = pageLabel
        return scroll
    }

    func updateUIView(_ scroll: UIScrollView, context: Context) {
        context.coordinator.onLookup = onLookup
        context.coordinator.overlayCtrl.pageLabel = pageLabel
        context.coordinator.overlayCtrl.languageHint = languageHint
        if let iv = context.coordinator.imageView, iv.bounds.size.width > 10 {
            let sz = iv.bounds.size
            DispatchQueue.main.async { onImageSizeReady(sz) }
        }
        let sig = "\(overlays.count)|\(Int(overlays.first?.rect.origin.x ?? 0))|\(Int(overlays.first?.rect.origin.y ?? 0))|\(Int(overlays.last?.rect.width ?? 0))|\(Int(overlays.last?.rect.height ?? 0))"
        if context.coordinator.renderedSignature != sig {
            context.coordinator.renderedSignature = sig
            context.coordinator.overlayCtrl.render(overlays: overlays)
        }
    }

    final class Coordinator: NSObject, UIScrollViewDelegate {
        var onLookup: (ComicBubbleLookupPayload) -> Void
        weak var imageView: UIImageView?
        let overlayCtrl = ComicBubbleOverlayController()
        var renderedSignature = ""

        init(onLookup: @escaping (ComicBubbleLookupPayload) -> Void) {
            self.onLookup = onLookup
            super.init()
            overlayCtrl.onLookup = { [weak self] p in self?.onLookup(p) }
        }

        func viewForZooming(in scrollView: UIScrollView) -> UIView? { imageView }
    }
}

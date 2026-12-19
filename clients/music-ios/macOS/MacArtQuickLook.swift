import AppKit
import Nuke
import NukeUI
import SwiftUI

/// Single-layer macOS Quick Look style frameless lightbox matching Hakoniwa's `music-art-lightbox.js`.
/// - Translucent warm mist backdrop letting the live stage breathe underneath.
/// - Center frameless full-resolution original image preserving exact natural aspect ratio (zero crop).
/// - Double-click or scroll-wheel inspect zoom (1x–3.5x) & pan.
/// - Single centered floating bottom dock: mini filmstrip + meta + Pin / Taste / Repair / Wallpaper / Export / Archive / Delete.
struct MacArtQuickLookOverlay: View {
    @Bindable var store: YinqiStore
    let song: Song
    let works: [SongArtImage]
    @Binding var selectedID: Int?
    var escapeStepToken: Int = 0
    var shortcutCommand: MacArtQuickLookShortcutCommand? = nil
    var shortcutCommandToken: Int = 0
    let onDrawMore: (SongArtImage?) -> Void
    let onDismiss: () -> Void

    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @State private var zoomScale: CGFloat = 1.0
    @State private var panOffset: CGSize = .zero
    @State private var dragBaseOffset: CGSize = .zero
    @State private var paramsOpen = false
    @State private var tasteOpen = false
    @State private var repairOpen = false
    @State private var repairDrafts: [Int: String] = [:]
    @State private var repairBusy = false
    @State private var confirmDelete = false
    @FocusState private var repairFocused: Bool

    private var currentIndex: Int {
        if let selectedID, let idx = works.firstIndex(where: { $0.id == selectedID }) {
            return idx
        }
        return 0
    }

    private var current: SongArtImage? {
        guard !works.isEmpty else { return nil }
        return works[min(max(0, currentIndex), works.count - 1)]
    }

    private var coverID: Int? {
        store.songArtCoverID(forLandscape: true)
    }

    private var repairBinding: Binding<String> {
        let id = current?.id ?? 0
        return Binding(
            get: { repairDrafts[id] ?? "" },
            set: { repairDrafts[id] = $0 }
        )
    }

    var body: some View {
        GeometryReader { geo in
            ZStack {
                // Warm translucent mist backdrop — click empty mist to close immediately
                ZStack {
                    Rectangle().fill(.ultraThinMaterial)
                    Color(red: 16 / 255, green: 15 / 255, blue: 14 / 255).opacity(0.46)
                }
                .ignoresSafeArea()
                .onTapGesture {
                    if paramsOpen || tasteOpen || repairOpen {
                        paramsOpen = false
                        tasteOpen = false
                        repairOpen = false
                    } else {
                        onDismiss()
                    }
                }

                // Center frameless original artwork (zero crop, exact aspect ratio)
                if let art = current {
                    originalStage(art, viewport: geo.size)
                }

                // Left / Right circular arrows
                if works.count > 1 {
                    HStack {
                        navArrow("chevron.left", help: "上一张 (←)") { step(-1) }
                        Spacer()
                        navArrow("chevron.right", help: "下一张 (→)") { step(1) }
                    }
                    .padding(.horizontal, 22)
                }

                // Top-right minimal close button
                VStack {
                    HStack {
                        Spacer()
                        Button(action: onDismiss) {
                            Image(systemName: "xmark")
                                .font(.system(size: 13, weight: .semibold))
                                .foregroundStyle(MacArtFloatTokens.ink.opacity(0.88))
                                .frame(width: 34, height: 34)
                                .background(Color.white.opacity(0.11), in: Circle())
                        }
                        .buttonStyle(.plain)
                        .help("关闭速览 (Esc)")
                    }
                    .padding(.top, 16)
                    .padding(.trailing, 20)
                    Spacer()
                }

                // Bottom floating dock + optional secondary Params / Taste / Repair pill above it
                VStack(spacing: 10) {
                    Spacer()

                    if paramsOpen, let art = current {
                        quickLookParamsPill(art)
                            .transition(.opacity.combined(with: .move(edge: .bottom)))
                    }

                    if tasteOpen, let art = current {
                        quickLookTastePill(art)
                            .transition(.opacity.combined(with: .move(edge: .bottom)))
                    }

                    if repairOpen, let art = current {
                        quickLookRepairPill(art)
                            .transition(.opacity.combined(with: .move(edge: .bottom)))
                    }

                    if let art = current {
                        bottomDock(art)
                    }
                }
                .padding(.bottom, 18)
                .padding(.horizontal, 20)
            }
            .frame(width: geo.size.width, height: geo.size.height)
        }
        .ignoresSafeArea()
        .onChange(of: shortcutCommandToken) { _, _ in
            guard let command = shortcutCommand, !repairFocused else { return }
            switch command {
            case .step(let delta):
                step(delta)
            case .toggleCoverPin:
                guard let art = current else { return }
                if coverID == art.id {
                    store.unpinSongArtCover(songID: song.id, isPortrait: false, song: song)
                } else {
                    store.pinSongArtWithOrientation(songID: song.id, imageID: art.id, isPortrait: false, song: song)
                }
            case .archiveCurrent:
                guard let art = current else { return }
                Task {
                    let nextID = works.count > 1 ? MacArtStage.advance(art.id, by: 1, in: works.map(\.id)) : nil
                    if await store.archiveSongArtImage(imageID: art.id, archived: true, songID: song.id) {
                        if let nextID, nextID != art.id { selectedID = nextID }
                        else { onDismiss() }
                    }
                }
            case .requestDeleteCurrent:
                guard current != nil else { return }
                confirmDelete = true
            }
        }
        .confirmationDialog("永久删除这张曲绘？", isPresented: $confirmDelete, titleVisibility: .visible) {
            if let art = current {
                Button("永久删除", role: .destructive) {
                    Task {
                        let nextID = works.count > 1 ? MacArtStage.advance(art.id, by: 1, in: works.map(\.id)) : nil
                        if await store.deleteSongArtImage(art, songID: song.id) {
                            if let nextID, nextID != art.id { selectedID = nextID }
                            else { onDismiss() }
                        }
                    }
                }
            }
            Button("取消", role: .cancel) {}
        } message: {
            Text("将从本地与服务器永久删除，无法恢复。")
        }
        .animation(reduceMotion ? nil : .easeOut(duration: 0.16), value: paramsOpen)
        .animation(reduceMotion ? nil : .easeOut(duration: 0.16), value: tasteOpen)
        .animation(reduceMotion ? nil : .easeOut(duration: 0.16), value: repairOpen)
        .onChange(of: escapeStepToken) { _, _ in
            if paramsOpen || tasteOpen || repairOpen {
                paramsOpen = false
                tasteOpen = false
                repairOpen = false
                repairFocused = false
            } else {
                onDismiss()
            }
        }
    }

    private func originalStage(_ art: SongArtImage, viewport: CGSize) -> some View {
        let ratio: CGFloat = {
            if let w = art.width, let h = art.height, w > 0, h > 0 {
                return CGFloat(w) / CGFloat(h)
            }
            return 1.5
        }()
        let maxW = min(1240, viewport.width * 0.88)
        let maxH = max(240, viewport.height - 136)
        let fittedW = min(maxW, maxH * ratio)
        let fittedH = fittedW / ratio
        let url = MacArtExportHelper.resolvedURL(store: store, path: art.url)

        return ZStack {
            if let url {
                LazyImage(url: url) { state in
                    if let img = state.image {
                        img.resizable().scaledToFit()
                    } else {
                        ProgressView().controlSize(.regular)
                    }
                }
                .pipeline(store.library.imagePipeline)
                .id(art.id)
            }
        }
        .frame(width: fittedW, height: fittedH)
        .scaleEffect(zoomScale)
        .offset(panOffset)
        .clipShape(.rect(cornerRadius: 6, style: .continuous))
        .shadow(color: .black.opacity(0.48), radius: 32, y: 16)
        .contentShape(Rectangle())
        .onTapGesture(count: 2) {
            withAnimation(.easeOut(duration: 0.18)) {
                if zoomScale > 1.05 {
                    zoomScale = 1.0
                    panOffset = .zero
                    dragBaseOffset = .zero
                } else {
                    zoomScale = 2.0
                }
            }
        }
        .gesture(
            DragGesture()
                .onChanged { value in
                    guard zoomScale > 1.02 else { return }
                    panOffset = CGSize(
                        width: dragBaseOffset.width + value.translation.width,
                        height: dragBaseOffset.height + value.translation.height
                    )
                }
                .onEnded { _ in
                    dragBaseOffset = panOffset
                }
        )
        .onChange(of: art.id) { _, _ in
            zoomScale = 1.0
            panOffset = .zero
            dragBaseOffset = .zero
        }
    }

    private func navArrow(_ icon: String, help: String, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            Image(systemName: icon)
                .font(.system(size: 14, weight: .semibold))
                .foregroundStyle(MacArtFloatTokens.ink.opacity(0.90))
                .frame(width: 38, height: 38)
                .background(Color.white.opacity(0.11), in: Circle())
        }
        .buttonStyle(.plain)
        .help(help)
    }

    private func bottomDock(_ art: SongArtImage) -> some View {
        let isCover = coverID == art.id
        let meta = [
            "\(currentIndex + 1)/\(works.count)",
            art.styleLabel,
            art.formLabel
        ].compactMap { $0 }.filter { !$0.isEmpty }.joined(separator: " · ")

        return HStack(spacing: 12) {
            if works.count > 1 {
                let strip = HStack(spacing: 5) {
                    ForEach(works) { item in
                        let active = item.id == art.id
                        let thumbURL = MacArtExportHelper.resolvedURL(store: store, path: item.thumbUrl ?? item.url)
                        Button {
                            selectedID = item.id
                        } label: {
                            ZStack {
                                Color.white.opacity(0.08)
                                if let thumbURL {
                                    LazyImage(url: thumbURL) { state in
                                        if let img = state.image { img.resizable().scaledToFill() }
                                    }
                                    .pipeline(store.library.imagePipeline)
                                    .processors([.resize(size: CGSize(width: 96, height: 64), contentMode: .aspectFill)])
                                }
                            }
                            .frame(width: 48, height: 31)
                            .clipShape(.rect(cornerRadius: 5, style: .continuous))
                            .overlay(
                                RoundedRectangle(cornerRadius: 5)
                                    .strokeBorder(active ? MacArtFloatTokens.solidFill : .clear, lineWidth: 1.5)
                            )
                            .opacity(active ? 1.0 : 0.62)
                        }
                        .buttonStyle(.plain)
                    }
                }
                ViewThatFits(in: .horizontal) {
                    strip
                    ScrollView(.horizontal, showsIndicators: false) {
                        strip
                    }
                    .frame(maxWidth: 380)
                }
            }

            Text(meta)
                .font(.system(size: 12, weight: .medium).monospacedDigit())
                .foregroundStyle(MacArtFloatTokens.ink.opacity(0.82))
                .lineLimit(1)

            Divider().frame(height: 16).overlay(Color.white.opacity(0.16))

            HStack(spacing: 4) {
                dockIcon(isCover ? "pin.fill" : "pin", active: isCover, help: isCover ? "取消主封面 (P)" : "设为主封面 (P)") {
                    if isCover {
                        store.unpinSongArtCover(songID: song.id, isPortrait: false, song: song)
                    } else {
                        store.pinSongArtWithOrientation(songID: song.id, imageID: art.id, isPortrait: false, song: song)
                    }
                }
                dockIcon("info.circle", active: paramsOpen, help: "查看创作参数") {
                    paramsOpen.toggle()
                    if paramsOpen {
                        tasteOpen = false
                        repairOpen = false
                    }
                }
                dockIcon("heart.text.square", active: tasteOpen, help: "打分与标感觉") {
                    tasteOpen.toggle()
                    if tasteOpen {
                        paramsOpen = false
                        repairOpen = false
                    }
                }
                dockIcon("wand.and.stars", active: repairOpen, help: "局部无痕修补") {
                    repairOpen.toggle()
                    if repairOpen {
                        paramsOpen = false
                        tasteOpen = false
                        repairFocused = true
                    }
                }
                dockIcon("macwindow", help: "设为桌面壁纸") {
                    Task { await MacArtExportHelper.setAsDesktopWallpaper(store: store, imageID: art.id, title: song.title, path: art.url) }
                }
                dockIcon("square.and.arrow.down", help: "导出原图") {
                    Task { await MacArtExportHelper.exportOriginalImage(store: store, imageID: art.id, title: song.title, path: art.url) }
                }
                dockIcon("eye.slash", help: "归档隐藏 (⌫)") {
                    Task {
                        let nextID = works.count > 1 ? MacArtStage.advance(art.id, by: 1, in: works.map(\.id)) : nil
                        if await store.archiveSongArtImage(imageID: art.id, archived: true, songID: song.id) {
                            if let nextID, nextID != art.id { selectedID = nextID }
                            else { onDismiss() }
                        }
                    }
                }
                dockIcon("trash", help: "永久删除 (⇧⌫)") {
                    confirmDelete = true
                }
                MacArtFloatTextButton(title: "再画", systemImage: "pencil", prominent: true, fontSize: 12) {
                    let target = current
                    onDismiss()
                    onDrawMore(target)
                }
                .fixedSize()
                .help("基于当前图画风再画一张")
            }
        }
        .padding(.horizontal, 14)
        .padding(.vertical, 9)
        .background(Color(red: 18 / 255, green: 17 / 255, blue: 16 / 255).opacity(0.68), in: RoundedRectangle(cornerRadius: 18, style: .continuous))
        .overlay(
            RoundedRectangle(cornerRadius: 18, style: .continuous)
                .strokeBorder(Color.white.opacity(0.16), lineWidth: 0.75)
        )
        .shadow(color: .black.opacity(0.46), radius: 22, y: 10)
    }

    private func dockIcon(_ icon: String, active: Bool = false, help: String, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            Image(systemName: icon)
                .font(.system(size: 13, weight: .medium))
                .foregroundStyle(active ? MacArtFloatTokens.warmAmber : MacArtFloatTokens.ink.opacity(0.84))
                .frame(width: 30, height: 30)
                .background(active ? MacArtFloatTokens.warmAmber.opacity(0.18) : Color.clear, in: Circle())
        }
        .buttonStyle(.plain)
        .help(help)
    }

    private func quickLookParamsPill(_ art: SongArtImage) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            Text("创作参数")
                .font(.system(size: 11.5, weight: .semibold))
                .foregroundStyle(MacArtFloatTokens.ink.opacity(0.62))
            MacArtCreationParamsGrid(params: art.displayCreationParams)
        }
        .frame(width: 440, alignment: .leading)
        .padding(.horizontal, 16)
        .padding(.vertical, 12)
        .background(Color(red: 20 / 255, green: 19 / 255, blue: 18 / 255).opacity(0.86), in: RoundedRectangle(cornerRadius: 16, style: .continuous))
        .overlay(RoundedRectangle(cornerRadius: 16).strokeBorder(Color.white.opacity(0.14), lineWidth: 0.7))
    }

    private func quickLookTastePill(_ art: SongArtImage) -> some View {
        let activeTaste = Set(art.tasteTags)
        let activeDefects = Set(art.defectTags)
        return VStack(spacing: 8) {
            HStack(spacing: 2) {
                ForEach(MacArtFloatTokens.ratings, id: \.value) { r in
                    MacArtFloatTextButton(title: r.label, selected: (art.rating ?? 0) == r.value, fontSize: 12) {
                        Task {
                            _ = await store.saveSongArtFeedback(
                                imageID: art.id, tasteTags: art.tasteTags, defectTags: art.defectTags,
                                rating: r.value, songID: song.id
                            )
                        }
                    }
                }
            }
            MacWrapChipLayout(horizontalSpacing: 5, verticalSpacing: 5) {
                ForEach(SongArtTasteTag.positiveTags) { t in
                    quickTasteChip(t.label, selected: activeTaste.contains(t.label), positive: true) {
                        var next = art.tasteTags
                        if let i = next.firstIndex(of: t.label) { next.remove(at: i) } else { next.append(t.label) }
                        Task { _ = await store.saveSongArtFeedback(imageID: art.id, tasteTags: next, defectTags: art.defectTags, rating: art.rating, songID: song.id) }
                    }
                }
                ForEach(SongArtTasteTag.negativeTags) { t in
                    quickTasteChip(t.label, selected: activeTaste.contains(t.label), positive: false) {
                        var next = art.tasteTags
                        if let i = next.firstIndex(of: t.label) { next.remove(at: i) } else { next.append(t.label) }
                        Task { _ = await store.saveSongArtFeedback(imageID: art.id, tasteTags: next, defectTags: art.defectTags, rating: art.rating, songID: song.id) }
                    }
                }
                ForEach(SongArtDefectTag.allCases) { d in
                    quickTasteChip(d.label, selected: activeDefects.contains(d.label), positive: false) {
                        var next = art.defectTags
                        if let i = next.firstIndex(of: d.label) { next.remove(at: i) } else { next.append(d.label) }
                        Task { _ = await store.saveSongArtFeedback(imageID: art.id, tasteTags: art.tasteTags, defectTags: next, rating: art.rating, songID: song.id) }
                    }
                }
            }
            .frame(maxWidth: 500)
        }
        .padding(.horizontal, 16)
        .padding(.vertical, 12)
        .background(Color(red: 20 / 255, green: 19 / 255, blue: 18 / 255).opacity(0.84), in: RoundedRectangle(cornerRadius: 16, style: .continuous))
        .overlay(RoundedRectangle(cornerRadius: 16).strokeBorder(Color.white.opacity(0.14), lineWidth: 0.7))
    }

    private func quickTasteChip(_ label: String, selected: Bool, positive: Bool, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            Text(label)
                .font(.system(size: 11.5, weight: selected ? .bold : .medium))
                .foregroundStyle(selected ? (positive ? MacArtFloatTokens.warmAmberInk : MacArtFloatTokens.softRoseInk) : MacArtFloatTokens.ink.opacity(0.76))
                .padding(.horizontal, 9)
                .padding(.vertical, 4)
                .background(selected ? (positive ? MacArtFloatTokens.warmAmber.opacity(0.26) : MacArtFloatTokens.softRose.opacity(0.26)) : Color.white.opacity(0.08), in: Capsule())
        }
        .buttonStyle(.plain)
    }

    private func quickLookRepairPill(_ art: SongArtImage) -> some View {
        VStack(spacing: 8) {
            HStack(spacing: 4) {
                ForEach(MacArtFloatTokens.repairQuickChips, id: \.label) { chip in
                    MacArtFloatTextButton(title: chip.label, fontSize: 11.5, disabled: repairBusy) {
                        repairDrafts[art.id] = chip.prompt
                        repairFocused = true
                    }
                }
            }
            HStack(spacing: 8) {
                TextField("局部修补说明…", text: repairBinding)
                    .textFieldStyle(.plain)
                    .font(.system(size: 12.5))
                    .foregroundStyle(MacArtFloatTokens.ink)
                    .focused($repairFocused)
                    .padding(.vertical, 5)
                    .overlay(alignment: .bottom) {
                        Rectangle().fill(MacArtFloatTokens.ink.opacity(0.26)).frame(height: 1)
                    }
                    .onSubmit { submitRepair(art) }
                MacArtSolidCTA(title: repairBusy ? "提交中…" : "修补", compact: true, disabled: repairBusy) {
                    submitRepair(art)
                }
            }
            .frame(width: 460)
        }
        .padding(.horizontal, 16)
        .padding(.vertical, 12)
        .background(Color(red: 20 / 255, green: 19 / 255, blue: 18 / 255).opacity(0.84), in: RoundedRectangle(cornerRadius: 16, style: .continuous))
        .overlay(RoundedRectangle(cornerRadius: 16).strokeBorder(Color.white.opacity(0.14), lineWidth: 0.7))
    }

    private func submitRepair(_ art: SongArtImage) {
        let text = (repairDrafts[art.id] ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        guard !text.isEmpty, !repairBusy else { return }
        repairBusy = true
        Task {
            let ok = await store.repairSongArtImage(imageID: art.id, songID: song.id, isPortrait: false, note: text)
            repairBusy = false
            if ok {
                repairDrafts.removeValue(forKey: art.id)
                repairOpen = false
            }
        }
    }

    private func step(_ delta: Int) {
        guard works.count > 1 else { return }
        selectedID = MacArtStage.advance(current?.id, by: delta, in: works.map(\.id))
    }
}

/// 曲绘创作参数只读清单（左小灰键名、右清晰键值，细分隔线，无冗余套框），供大图速览、舞台抽屉与画册详情共用。
struct MacArtCreationParamsGrid: View {
    let params: [SongArtCreationParam]

    var body: some View {
        if params.isEmpty {
            Text("这幅旧作未记录详细创作参数")
                .font(.system(size: 12))
                .foregroundStyle(MacArtFloatTokens.ink.opacity(0.56))
        } else {
            VStack(alignment: .leading, spacing: 0) {
                ForEach(Array(params.enumerated()), id: \.element.id) { idx, item in
                    HStack(alignment: .firstTextBaseline, spacing: 12) {
                        Text(item.label)
                            .font(.system(size: 11.5, weight: .medium))
                            .foregroundStyle(MacArtFloatTokens.ink.opacity(0.56))
                            .frame(width: 70, alignment: .leading)
                        Text(item.value)
                            .font(.system(size: 12, weight: .medium).monospacedDigit())
                            .foregroundStyle(MacArtFloatTokens.ink.opacity(0.92))
                            .fixedSize(horizontal: false, vertical: true)
                            .textSelection(.enabled)
                        Spacer(minLength: 0)
                    }
                    .padding(.vertical, 5.5)

                    if idx < params.count - 1 {
                        Rectangle()
                            .fill(Color.white.opacity(0.08))
                            .frame(height: 0.5)
                    }
                }
            }
        }
    }
}

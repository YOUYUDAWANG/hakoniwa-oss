import SwiftUI
import UIKit

enum GalleryIOSPalette {
    static let darkInk = Color(red: 0.067, green: 0.067, blue: 0.063)       // #111110 暖黑
    static let lightPaper = Color(red: 0.965, green: 0.957, blue: 0.941)    // #F6F4F0 暖纸
    static let rose = Color(red: 0.882, green: 0.114, blue: 0.282)          // #E11D48 仅给收藏
    static let darkText = Color(red: 0.953, green: 0.941, blue: 0.918)      // #F3F0EA
    static let lightText = Color(red: 0.110, green: 0.106, blue: 0.098)     // #1C1B19
    static let destructive = Color(red: 0.863, green: 0.231, blue: 0.212)

    static func background(for scheme: ColorScheme) -> Color {
        scheme == .dark ? darkInk : lightPaper
    }

    static func elevated(for scheme: ColorScheme) -> Color {
        scheme == .dark ? Color(red: 0.110, green: 0.106, blue: 0.100) : Color(red: 0.996, green: 0.992, blue: 0.985)
    }

    static func primaryInk(for scheme: ColorScheme) -> Color {
        scheme == .dark ? darkText : lightText
    }

    static func secondaryInk(for scheme: ColorScheme) -> Color {
        scheme == .dark ? darkText.opacity(0.66) : lightText.opacity(0.60)
    }

    static func inverseInk(for scheme: ColorScheme) -> Color {
        scheme == .dark ? darkInk : lightPaper
    }

    static func hairline(for scheme: ColorScheme) -> Color {
        scheme == .dark ? Color.white.opacity(0.11) : lightText.opacity(0.11)
    }

    static func chipFill(for scheme: ColorScheme) -> Color {
        scheme == .dark ? Color.white.opacity(0.08) : lightText.opacity(0.06)
    }

    static func chromeTint(for scheme: ColorScheme) -> Color {
        scheme == .dark ? darkInk.opacity(0.66) : Color.white.opacity(0.82)
    }

    static func chromeShadow(for scheme: ColorScheme) -> Color {
        scheme == .dark ? Color.black.opacity(0.32) : Color(red: 0.11, green: 0.10, blue: 0.08).opacity(0.09)
    }
}

/// 深浅自适应半透明 Toast 胶囊（浅色暖纸下为通透霜白胶囊，彻底告别脏黑条）。
struct GalleryIOSToastPill: View {
    let message: String
    @Environment(\.colorScheme) private var colorScheme

    var body: some View {
        Text(message)
            .font(.subheadline.weight(.medium))
            .foregroundStyle(GalleryIOSPalette.primaryInk(for: colorScheme))
            .padding(.horizontal, 16)
            .padding(.vertical, 10)
            .background(.ultraThinMaterial, in: Capsule())
            .background(GalleryIOSPalette.chromeTint(for: colorScheme), in: Capsule())
            .overlay(Capsule().strokeBorder(GalleryIOSPalette.hairline(for: colorScheme), lineWidth: 0.5))
            .shadow(color: GalleryIOSPalette.chromeShadow(for: colorScheme), radius: 12, y: 4)
            .allowsHitTesting(false)
    }
}

/// 自绘单色极细胶囊进度滑杆（供 iOS 大图多页与漫画阅读器共用，零系统蓝）。
struct GalleryIOSCapsuleSlider: View {
    @Binding var value: Double
    let range: ClosedRange<Double>
    var onEditingChanged: ((Bool) -> Void)?
    @Environment(\.colorScheme) private var colorScheme
    @State private var isDragging = false

    private var fraction: CGFloat {
        let span = range.upperBound - range.lowerBound
        guard span > 0 else { return 0 }
        return CGFloat(min(1, max(0, (value - range.lowerBound) / span)))
    }

    var body: some View {
        GeometryReader { geo in
            let w = max(1, geo.size.width)
            let trackH: CGFloat = isDragging ? 5 : 3.5
            let knob: CGFloat = isDragging ? 15 : 11
            let ink = GalleryIOSPalette.primaryInk(for: colorScheme)

            ZStack(alignment: .leading) {
                Capsule()
                    .fill(ink.opacity(0.18))
                    .frame(height: trackH)
                Capsule()
                    .fill(ink.opacity(0.90))
                    .frame(width: max(trackH, w * fraction), height: trackH)
                Circle()
                    .fill(ink)
                    .frame(width: knob, height: knob)
                    .offset(x: min(w - knob, max(0, w * fraction - knob / 2)))
            }
            .frame(maxHeight: .infinity)
            .contentShape(Rectangle())
            .gesture(
                DragGesture(minimumDistance: 0)
                    .onChanged { g in
                        if !isDragging {
                            isDragging = true
                            onEditingChanged?(true)
                        }
                        let ratio = min(1, max(0, g.location.x / w))
                        value = range.lowerBound + Double(ratio) * (range.upperBound - range.lowerBound)
                    }
                    .onEnded { _ in
                        isDragging = false
                        onEditingChanged?(false)
                    }
            )
        }
        .frame(height: 24)
    }
}

/// 轻盈流式标签排布布局（用于详情页双语标签胶囊、搜索历史胶囊）。
struct GalleryIOSFlowLayout: Layout {
    var spacing: CGFloat = 6
    var lineSpacing: CGFloat = 6

    func sizeThatFits(proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) -> CGSize {
        let maxW = proposal.width ?? 320
        var x: CGFloat = 0
        var y: CGFloat = 0
        var rowH: CGFloat = 0
        for sub in subviews {
            let sz = sub.sizeThatFits(.unspecified)
            if x > 0, x + sz.width > maxW {
                x = 0
                y += rowH + lineSpacing
                rowH = 0
            }
            x += sz.width + spacing
            rowH = max(rowH, sz.height)
        }
        return CGSize(width: maxW, height: y + rowH)
    }

    func placeSubviews(in bounds: CGRect, proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) {
        var x = bounds.minX
        var y = bounds.minY
        var rowH: CGFloat = 0
        for sub in subviews {
            let sz = sub.sizeThatFits(.unspecified)
            if x > bounds.minX, x + sz.width > bounds.maxX {
                x = bounds.minX
                y += rowH + lineSpacing
                rowH = 0
            }
            sub.place(at: CGPoint(x: x, y: y), proposal: ProposedViewSize(sz))
            x += sz.width + spacing
            rowH = max(rowH, sz.height)
        }
    }
}

private struct GalleryIOSSharePayload: Identifiable {
    let id = UUID()
    let items: [Any]
}

private struct ActivitySheet: UIViewControllerRepresentable {
    let items: [Any]

    func makeUIViewController(context: Context) -> UIActivityViewController {
        UIActivityViewController(activityItems: items, applicationActivities: nil)
    }

    func updateUIViewController(_ uiViewController: UIActivityViewController, context: Context) {}
}

struct GalleryIOSLightboxView: View {
    private struct DrillFrame {
        let items: [GalleryIOSItem]
        let index: Int
        let page: Int
    }

    @Bindable var store: GalleryIOSStore
    @Binding var items: [GalleryIOSItem]
    @State var currentIndex: Int
    let onTagTap: (String, String) -> Void
    let onAuthorTap: (String, String, String, Bool) -> Void
    let onDismiss: () -> Void

    @Environment(\.colorScheme) private var colorScheme
    @State private var activeItems: [GalleryIOSItem] = []
    @State private var drillStack: [DrillFrame] = []
    @State private var currentPage: Int = 0
    @State private var showChrome: Bool = true
    @State private var showInfo: Bool = false
    @State private var dragOffsetY: CGFloat = 0
    @State private var isDraggingDown: Bool = false
    @State private var sharePayload: GalleryIOSSharePayload?
    @State private var preparingShare: Bool = false
    @State private var savedFlash: Bool = false
    @State private var activeLoadedImage: UIImage?

    private var displayedItems: [GalleryIOSItem] {
        activeItems.isEmpty ? items : activeItems
    }

    private var currentItem: GalleryIOSItem? {
        let list = displayedItems
        guard currentIndex >= 0, currentIndex < list.count else { return nil }
        return list[currentIndex]
    }

    private var backdropColor: Color {
        GalleryIOSPalette.background(for: colorScheme)
    }

    private var chromeInk: Color {
        GalleryIOSPalette.primaryInk(for: colorScheme)
    }

    private var backdropOpacity: Double {
        let progress = min(1.0, max(0.0, Double(dragOffsetY) / 360.0))
        return max(0.14, 1.0 - progress * 0.86)
    }

    private var dragScale: CGFloat {
        let progress = min(1.0, max(0.0, dragOffsetY / 1200.0))
        return max(0.84, 1.0 - progress * 0.16)
    }

    var body: some View {
        ZStack {
            backdropColor
                .opacity(backdropOpacity)
                .ignoresSafeArea()

            TabView(selection: $currentIndex) {
                ForEach(Array(displayedItems.enumerated()), id: \.element.id) { idx, item in
                    LightboxItemPage(
                        item: item,
                        page: idx == currentIndex ? currentPage : 0,
                        isNearby: abs(idx - currentIndex) <= 1,
                        isCurrent: idx == currentIndex,
                        loader: store.imageLoader,
                        onLoadedImageChange: { img in
                            if idx == currentIndex {
                                activeLoadedImage = img
                            }
                        },
                        onSingleTap: {
                            withAnimation(.easeInOut(duration: 0.16)) {
                                showChrome.toggle()
                            }
                        },
                        onPullChanged: { dy in
                            isDraggingDown = true
                            dragOffsetY = max(0, dy)
                            if showChrome && dy > 16 {
                                withAnimation(.easeOut(duration: 0.12)) { showChrome = false }
                            }
                        },
                        onPullEnded: { dy, velocityY in
                            isDraggingDown = false
                            if dy > 110 || (dy > 40 && velocityY > 650) {
                                withAnimation(.easeOut(duration: 0.18)) {
                                    dragOffsetY = 520
                                }
                                if !drillStack.isEmpty {
                                    dragOffsetY = 0
                                    popDrill()
                                } else {
                                    onDismiss()
                                }
                            } else {
                                withAnimation(.spring(response: 0.28, dampingFraction: 0.82)) {
                                    dragOffsetY = 0
                                }
                            }
                        }
                    )
                    .tag(idx)
                }
            }
            .tabViewStyle(.page(indexDisplayMode: .never))
            .offset(y: dragOffsetY)
            .scaleEffect(dragScale)
            .onChange(of: currentIndex) { _, _ in
                currentPage = 0
                activeLoadedImage = nil
                savedFlash = false
            }
            .task(id: "\(displayedItems.first?.id ?? "")#\(currentIndex)") {
                await preloadNeighbors(around: currentIndex)
            }

            if showChrome && !isDraggingDown, let item = currentItem {
                VStack {
                    topBar(item: item)
                    Spacer()
                    bottomBar(item: item)
                }
                .transition(.opacity)
            }

            if let toast = store.toastMessage {
                VStack {
                    Spacer()
                    GalleryIOSToastPill(message: toast)
                        .padding(.bottom, showChrome ? (currentItem?.pageCount ?? 1 > 1 ? 186 : 108) : 36)
                }
                .transition(.move(edge: .bottom).combined(with: .opacity))
                .animation(.easeInOut(duration: 0.18), value: store.toastMessage)
            }
        }
        .onAppear {
            if activeItems.isEmpty { activeItems = items }
        }
        .statusBarHidden(!showChrome)
        .sheet(isPresented: $showInfo) {
            if let item = currentItem {
                LightboxDetailSheet(
                    store: store,
                    item: item,
                    loadedImage: activeLoadedImage,
                    onTagTap: { tag, source in
                        showInfo = false
                        onTagTap(tag, source)
                    },
                    onAuthorTap: { id, name, avatar, followed in
                        showInfo = false
                        onAuthorTap(id, name, avatar, followed)
                    },
                    onDrill: { list, idx in
                        showInfo = false
                        drillInto(list: list, index: idx)
                    }
                )
                .presentationDetents([.medium, .large])
                .presentationDragIndicator(.visible)
            }
        }
        .sheet(item: $sharePayload) { payload in
            ActivitySheet(items: payload.items)
        }
    }

    private func drillInto(list: [GalleryIOSItem], index: Int) {
        guard index >= 0, index < list.count else { return }
        drillStack.append(DrillFrame(items: displayedItems, index: currentIndex, page: currentPage))
        activeItems = list
        currentIndex = index
        currentPage = 0
        activeLoadedImage = nil
        savedFlash = false
    }

    private func popDrill() {
        guard let prev = drillStack.popLast() else {
            onDismiss()
            return
        }
        activeItems = prev.items
        currentIndex = min(max(0, prev.index), max(0, prev.items.count - 1))
        currentPage = prev.page
        activeLoadedImage = nil
        savedFlash = false
    }

    private func preloadNeighbors(around index: Int) async {
        let list = displayedItems
        let targets = [index + 1, index - 1].filter { $0 >= 0 && $0 < list.count }
        for targetIdx in targets {
            guard !Task.isCancelled else { return }
            let neighbor = list[targetIdx]
            let path = neighbor.regularURL(page: 0)
            let cid = neighbor.cacheID("r", page: 0)
            if store.imageLoader.cachedImage(rawPath: path, cacheID: cid, maxPixel: 2400) == nil {
                _ = await store.imageLoader.loadImage(
                    rawPath: path,
                    fallbackPath: neighbor.regularFallback,
                    cacheID: cid,
                    maxPixel: 2400
                )
            }
        }
    }

    private func topBar(item: GalleryIOSItem) -> some View {
        HStack(spacing: 10) {
            Button {
                if !drillStack.isEmpty { popDrill() } else { onDismiss() }
            } label: {
                HStack(spacing: 4) {
                    Image(systemName: drillStack.isEmpty ? "xmark" : "chevron.left")
                        .font(.subheadline.weight(.semibold))
                    if !drillStack.isEmpty {
                        Text("上一张 (\(drillStack.count))")
                            .font(.caption.weight(.semibold))
                    }
                }
                .foregroundStyle(chromeInk)
                .padding(.horizontal, drillStack.isEmpty ? 0 : 12)
                .frame(minWidth: 38, minHeight: 38)
                .background(.ultraThinMaterial, in: Capsule())
                .background(GalleryIOSPalette.chromeTint(for: colorScheme), in: Capsule())
                .overlay(Capsule().strokeBorder(GalleryIOSPalette.hairline(for: colorScheme), lineWidth: 0.5))
                .shadow(color: GalleryIOSPalette.chromeShadow(for: colorScheme), radius: 8, y: 2)
            }
            .buttonStyle(.plain)

            if !item.title.isEmpty || !item.author.isEmpty {
                VStack(alignment: .leading, spacing: 1) {
                    Text(item.title.isEmpty ? "无题" : item.title)
                        .font(.subheadline.weight(.semibold))
                        .foregroundStyle(chromeInk)
                        .lineLimit(1)
                    if !item.author.isEmpty {
                        Text(item.author)
                            .font(.caption)
                            .foregroundStyle(GalleryIOSPalette.secondaryInk(for: colorScheme))
                            .lineLimit(1)
                    }
                }
                .padding(.horizontal, 12)
                .padding(.vertical, 6)
                .background(.ultraThinMaterial, in: Capsule())
                .background(GalleryIOSPalette.chromeTint(for: colorScheme), in: Capsule())
                .overlay(Capsule().strokeBorder(GalleryIOSPalette.hairline(for: colorScheme), lineWidth: 0.5))
            }

            Spacer(minLength: 4)

            if !drillStack.isEmpty {
                Button(action: onDismiss) {
                    Image(systemName: "xmark")
                        .font(.subheadline.weight(.semibold))
                        .foregroundStyle(chromeInk)
                        .frame(width: 38, height: 38)
                        .background(.ultraThinMaterial, in: Circle())
                        .background(GalleryIOSPalette.chromeTint(for: colorScheme), in: Circle())
                        .overlay(Circle().strokeBorder(GalleryIOSPalette.hairline(for: colorScheme), lineWidth: 0.5))
                }
                .buttonStyle(.plain)
            }
        }
        .padding(.horizontal, 14)
        .padding(.top, 10)
    }

    private func bottomBar(item: GalleryIOSItem) -> some View {
        VStack(spacing: 10) {
            if item.pageCount > 1 {
                multiPageScrubber(item: item)
            }

            // 高频鉴赏动作栏：收藏 / 拷贝 / 存相册 / 分享 / 详情
            HStack(spacing: 20) {
                if item.isRemote {
                    Button {
                        let targetID = item.id
                        Task {
                            let next = await store.toggleFavorite(item)
                            if let idx = activeItems.firstIndex(where: { $0.id == targetID }) {
                                activeItems[idx].isFaved = next
                            }
                            if let idx = items.firstIndex(where: { $0.id == targetID }) {
                                items[idx].isFaved = next
                            }
                        }
                    } label: {
                        actionButtonLabel(
                            symbol: item.isFaved ? "heart.fill" : "heart",
                            title: item.isFaved ? "已收藏" : "收藏",
                            tint: item.isFaved ? GalleryIOSPalette.rose : chromeInk
                        )
                    }
                    .buttonStyle(.plain)
                }

                Button {
                    let page = currentPage
                    let snapshot = activeLoadedImage
                    Task { await store.copyImage(item: item, page: page, loadedImage: snapshot) }
                } label: {
                    actionButtonLabel(symbol: "doc.on.doc", title: "拷贝", tint: chromeInk)
                }
                .buttonStyle(.plain)

                Button {
                    let page = currentPage
                    Task {
                        let ok = await store.saveToPhotos(item: item, page: page)
                        if ok {
                            withAnimation(.easeInOut(duration: 0.18)) { savedFlash = true }
                            try? await Task.sleep(for: .seconds(1.5))
                            withAnimation(.easeInOut(duration: 0.2)) { savedFlash = false }
                        }
                    }
                } label: {
                    actionButtonLabel(
                        symbol: savedFlash ? "checkmark.circle.fill" : "square.and.arrow.down",
                        title: item.mineKind == "wall" ? "存壁纸" : "存相册",
                        tint: chromeInk
                    )
                }
                .buttonStyle(.plain)

                Button {
                    guard !preparingShare else { return }
                    let page = currentPage
                    let snapshot = activeLoadedImage
                    preparingShare = true
                    Task {
                        defer { preparingShare = false }
                        var shareItems: [Any] = []
                        if let img = await store.fetchOriginalImage(item: item, page: page, fallbackImage: snapshot) {
                            shareItems.append(img)
                        }
                        if let u = URL(string: item.link), !item.link.isEmpty {
                            shareItems.append(u)
                        }
                        if shareItems.isEmpty {
                            store.showToast("图片尚未加载完成，稍后再试")
                        } else {
                            sharePayload = GalleryIOSSharePayload(items: shareItems)
                        }
                    }
                } label: {
                    VStack(spacing: 3) {
                        if preparingShare {
                            ProgressView()
                                .controlSize(.mini)
                                .tint(chromeInk)
                                .frame(height: 18)
                        } else {
                            Image(systemName: "square.and.arrow.up")
                                .font(.system(size: 16, weight: .medium))
                                .foregroundStyle(chromeInk)
                                .frame(height: 18)
                        }
                        Text("分享")
                            .font(.caption2.weight(.medium))
                            .foregroundStyle(chromeInk.opacity(0.84))
                    }
                    .frame(minWidth: 38)
                }
                .buttonStyle(.plain)

                Button {
                    showInfo = true
                } label: {
                    actionButtonLabel(
                        symbol: item.isRemote ? "sparkles" : "info.circle",
                        title: item.isRemote ? "详情·相似" : "详情",
                        tint: chromeInk
                    )
                }
                .buttonStyle(.plain)
            }
            .padding(.horizontal, 22)
            .padding(.vertical, 10)
            .background(.ultraThinMaterial, in: Capsule())
            .background(GalleryIOSPalette.chromeTint(for: colorScheme), in: Capsule())
            .overlay(Capsule().strokeBorder(GalleryIOSPalette.hairline(for: colorScheme), lineWidth: 0.5))
            .shadow(color: GalleryIOSPalette.chromeShadow(for: colorScheme), radius: 14, y: 4)
        }
        .padding(.bottom, 18)
    }

    private func actionButtonLabel(symbol: String, title: String, tint: Color) -> some View {
        VStack(spacing: 3) {
            Image(systemName: symbol)
                .font(.system(size: 16, weight: .medium))
                .foregroundStyle(tint)
                .frame(height: 18)
            Text(title)
                .font(.caption2.weight(.medium))
                .foregroundStyle(chromeInk.opacity(0.84))
        }
        .frame(minWidth: 38)
    }

    /// 多图流畅阅读控制条：缩略图胶片条 + 单色极细可拖跳页滑杆
    private func multiPageScrubber(item: GalleryIOSItem) -> some View {
        VStack(spacing: 8) {
            ScrollViewReader { proxy in
                ScrollView(.horizontal, showsIndicators: false) {
                    HStack(spacing: 6) {
                        ForEach(0..<item.pageCount, id: \.self) { p in
                            FilmstripThumbView(
                                path: item.thumbURL(page: p),
                                cacheID: item.cacheID("t", page: p),
                                isSelected: p == currentPage,
                                loader: store.imageLoader
                            )
                            .id(p)
                            .onTapGesture {
                                currentPage = p
                            }
                        }
                    }
                    .padding(.horizontal, 10)
                }
                .frame(height: 48)
                .onChange(of: currentPage) { _, nextPage in
                    withAnimation(.easeOut(duration: 0.18)) {
                        proxy.scrollTo(nextPage, anchor: .center)
                    }
                }
            }

            HStack(spacing: 10) {
                Text("\(currentPage + 1) / \(item.pageCount)")
                    .font(.caption.monospacedDigit().weight(.semibold))
                    .foregroundStyle(chromeInk)
                    .frame(minWidth: 46, alignment: .leading)

                GalleryIOSCapsuleSlider(
                    value: Binding(
                        get: { Double(currentPage) },
                        set: { newVal in
                            let target = min(item.pageCount - 1, max(0, Int(round(newVal))))
                            if target != currentPage { currentPage = target }
                        }
                    ),
                    range: 0...Double(max(1, item.pageCount - 1))
                )
            }
            .padding(.horizontal, 14)
        }
        .padding(.vertical, 8)
        .background(.ultraThinMaterial, in: RoundedRectangle(cornerRadius: 18, style: .continuous))
        .background(GalleryIOSPalette.chromeTint(for: colorScheme), in: RoundedRectangle(cornerRadius: 18, style: .continuous))
        .overlay(RoundedRectangle(cornerRadius: 18, style: .continuous).strokeBorder(GalleryIOSPalette.hairline(for: colorScheme), lineWidth: 0.5))
        .padding(.horizontal, 16)
    }
}

private struct FilmstripThumbView: View {
    let path: String
    let cacheID: String
    let isSelected: Bool
    let loader: GalleryIOSImageLoader
    @Environment(\.colorScheme) private var colorScheme
    @State private var image: UIImage?

    var body: some View {
        let ink = GalleryIOSPalette.primaryInk(for: colorScheme)
        RoundedRectangle(cornerRadius: 6, style: .continuous)
            .fill(ink.opacity(0.08))
            .frame(width: 34, height: 44)
            .overlay {
                if let image {
                    Image(uiImage: image)
                        .resizable()
                        .scaledToFill()
                }
            }
            .clipShape(RoundedRectangle(cornerRadius: 6, style: .continuous))
            .overlay(
                RoundedRectangle(cornerRadius: 6, style: .continuous)
                    .strokeBorder(isSelected ? ink : Color.clear, lineWidth: 2)
            )
            .opacity(isSelected ? 1 : 0.52)
            .task(id: path) {
                if let hit = loader.cachedImage(rawPath: path, cacheID: cacheID, maxPixel: 160) {
                    image = hit
                    return
                }
                image = await loader.loadImage(rawPath: path, cacheID: cacheID, maxPixel: 160)
            }
    }
}

/// PinPix 风格可交互详情与相似作品推荐面板：支持点画师进作品流、点标签搜、相似作品瀑布流图内继续下钻！
private struct LightboxDetailSheet: View {
    @Bindable var store: GalleryIOSStore
    let item: GalleryIOSItem
    let loadedImage: UIImage?
    let onTagTap: (String, String) -> Void
    let onAuthorTap: (String, String, String, Bool) -> Void
    let onDrill: ([GalleryIOSItem], Int) -> Void

    @Environment(\.colorScheme) private var colorScheme
    @Environment(\.dismiss) private var dismiss

    @State private var authorInfo: GalleryIOSAuthorInfo?
    @State private var followed: Bool = false
    @State private var followPending: Bool = false
    @State private var captionExpanded: Bool = false
    @State private var relatedItems: [GalleryIOSItem] = []
    @State private var relatedNext: String = ""
    @State private var relatedLoading: Bool = false

    private var surfaceBG: Color { GalleryIOSPalette.background(for: colorScheme) }
    private var primaryInk: Color { GalleryIOSPalette.primaryInk(for: colorScheme) }
    private var secondaryInk: Color { GalleryIOSPalette.secondaryInk(for: colorScheme) }
    private var inverseInk: Color { GalleryIOSPalette.inverseInk(for: colorScheme) }

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(alignment: .leading, spacing: 16) {
                    // 画师行（可点进画师作品流 + 关注按钮）
                    if !item.author.isEmpty || (item.source == "pixiv" && !item.authorID.isEmpty) {
                        authorSection
                    }

                    // 标题与元信息
                    VStack(alignment: .leading, spacing: 6) {
                        Text(item.title.isEmpty ? (item.isRemote ? "无题" : "我的图") : item.title)
                            .font(.title3.weight(.semibold))
                            .foregroundStyle(primaryInk)

                        Text(metaLine)
                            .font(.caption)
                            .foregroundStyle(secondaryInk)
                    }

                    // 可折叠简介
                    if !item.caption.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                        VStack(alignment: .leading, spacing: 6) {
                            Text(item.caption.trimmingCharacters(in: .whitespacesAndNewlines))
                                .font(.subheadline)
                                .foregroundStyle(secondaryInk)
                                .lineLimit(captionExpanded ? nil : 3)
                            if item.caption.count > 90 {
                                Button(captionExpanded ? "收起简介" : "展开简介") {
                                    withAnimation(.easeInOut(duration: 0.16)) { captionExpanded.toggle() }
                                }
                                .font(.caption.weight(.medium))
                                .foregroundStyle(primaryInk.opacity(0.8))
                                .buttonStyle(.plain)
                            }
                        }
                    }

                    // 流式可点标签胶囊
                    if !item.tags.isEmpty {
                        GalleryIOSFlowLayout(spacing: 6, lineSpacing: 6) {
                            ForEach(item.tags) { tag in
                                Button {
                                    onTagTap(tag.name, item.source)
                                } label: {
                                    HStack(spacing: 3) {
                                        Text("#")
                                            .foregroundStyle(secondaryInk)
                                        Text(tag.displayText)
                                            .foregroundStyle(primaryInk)
                                    }
                                    .font(.caption.weight(.medium))
                                    .padding(.horizontal, 11)
                                    .padding(.vertical, 6)
                                    .background(GalleryIOSPalette.chipFill(for: colorScheme), in: Capsule())
                                    .overlay(Capsule().strokeBorder(GalleryIOSPalette.hairline(for: colorScheme), lineWidth: 0.5))
                                }
                                .buttonStyle(.plain)
                            }
                        }
                    }

                    // 相似作品推荐流（图内直接下钻）
                    if item.isRemote {
                        Divider()
                            .overlay(GalleryIOSPalette.hairline(for: colorScheme))
                            .padding(.top, 4)

                        HStack {
                            Text("相似作品推荐")
                                .font(.subheadline.weight(.semibold))
                                .foregroundStyle(primaryInk)
                            Spacer()
                            if relatedLoading && relatedItems.isEmpty {
                                ProgressView()
                                    .controlSize(.small)
                                    .tint(primaryInk)
                            }
                        }

                        if !relatedItems.isEmpty {
                            relatedGrid
                            if !relatedNext.isEmpty {
                                Button {
                                    Task { await loadMoreRelated(reset: false) }
                                } label: {
                                    HStack {
                                        Spacer()
                                        if relatedLoading {
                                            ProgressView().controlSize(.small).tint(primaryInk)
                                        } else {
                                            Text("加载更多相似作品")
                                                .font(.caption.weight(.medium))
                                                .foregroundStyle(secondaryInk)
                                        }
                                        Spacer()
                                    }
                                    .padding(.vertical, 10)
                                    .background(GalleryIOSPalette.chipFill(for: colorScheme), in: Capsule())
                                }
                                .buttonStyle(.plain)
                                .disabled(relatedLoading)
                            }
                        } else if !relatedLoading {
                            Text("暂无相似作品推荐")
                                .font(.caption)
                                .foregroundStyle(secondaryInk)
                                .padding(.vertical, 12)
                        }
                    }
                }
                .padding(.horizontal, 18)
                .padding(.top, 8)
                .padding(.bottom, 28)
            }
            .background(surfaceBG.ignoresSafeArea())
            .navigationTitle("作品详情")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .confirmationAction) {
                    Button("完成") { dismiss() }
                        .foregroundStyle(primaryInk)
                }
            }
        }
        .task(id: item.id) {
            followed = item.authorFollowed
            if item.source == "pixiv", !item.authorID.isEmpty {
                if let info = await store.fetchAuthorInfo(authorID: item.authorID) {
                    authorInfo = info
                    followed = info.followed
                }
            }
            if item.isRemote {
                await loadMoreRelated(reset: true)
            }
        }
    }

    private var authorSection: some View {
        let canOpenAuthor = item.source == "pixiv" && !item.authorID.isEmpty
        let displayName = authorInfo?.name.isEmpty == false ? authorInfo!.name : (item.author.isEmpty ? "画师" : item.author)
        let avatarURL = authorInfo?.avatar.isEmpty == false ? authorInfo!.avatar : item.authorAvatar

        return HStack(spacing: 12) {
            Button {
                guard canOpenAuthor else { return }
                onAuthorTap(item.authorID, displayName, avatarURL, followed)
            } label: {
                HStack(spacing: 10) {
                    DetailAuthorAvatar(url: avatarURL, name: displayName, loader: store.imageLoader)
                    VStack(alignment: .leading, spacing: 2) {
                        Text(displayName)
                            .font(.subheadline.weight(.semibold))
                            .foregroundStyle(primaryInk)
                            .lineLimit(1)
                        if canOpenAuthor {
                            let sub: String = {
                                if let info = authorInfo, (info.totalIllusts > 0 || info.totalManga > 0) {
                                    var parts: [String] = []
                                    if info.totalIllusts > 0 { parts.append("\(info.totalIllusts) 插画") }
                                    if info.totalManga > 0 { parts.append("\(info.totalManga) 漫画") }
                                    return parts.joined(separator: " · ") + " ›"
                                }
                                return "查看画师全部作品 ›"
                            }()
                            Text(sub)
                                .font(.caption)
                                .foregroundStyle(secondaryInk)
                                .lineLimit(1)
                        }
                    }
                }
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .disabled(!canOpenAuthor)

            Spacer(minLength: 8)

            if canOpenAuthor {
                Button {
                    guard !followPending else { return }
                    followPending = true
                    Task {
                        defer { followPending = false }
                        followed = await store.toggleFollowAuthor(authorID: item.authorID, name: displayName, currentlyFollowed: followed)
                    }
                } label: {
                    Text(followed ? "已关注" : "关注")
                        .font(.caption.weight(.semibold))
                        .foregroundStyle(followed ? primaryInk : inverseInk)
                        .padding(.horizontal, 14)
                        .padding(.vertical, 7)
                        .background(followed ? GalleryIOSPalette.chipFill(for: colorScheme) : primaryInk, in: Capsule())
                        .overlay(Capsule().strokeBorder(followed ? GalleryIOSPalette.hairline(for: colorScheme) : .clear, lineWidth: 0.5))
                }
                .buttonStyle(.plain)
                .opacity(followPending ? 0.55 : 1)
            }
        }
    }

    private var metaLine: String {
        var parts: [String] = []
        parts.append(item.isRemote ? item.source : (item.themeLabel.isEmpty ? "我的图" : item.themeLabel))
        if item.hasKnownDimensions {
            parts.append("\(Int(item.width)) × \(Int(item.height))")
        } else if let loaded = loadedImage {
            let pxW = Int(loaded.size.width * loaded.scale)
            let pxH = Int(loaded.size.height * loaded.scale)
            if pxW > 0 && pxH > 0 { parts.append("\(pxW) × \(pxH)") }
        }
        if item.pageCount > 1 { parts.append("\(item.pageCount)P") }
        if !item.createDate.isEmpty { parts.append(String(item.createDate.prefix(10))) }
        if !item.locationNote.isEmpty { parts.append(item.locationNote) }
        if item.isAI { parts.append("AI") }
        return parts.joined(separator: " · ")
    }

    private var relatedGrid: some View {
        let left = relatedItems.enumerated().filter { $0.offset % 2 == 0 }
        let right = relatedItems.enumerated().filter { $0.offset % 2 == 1 }
        return HStack(alignment: .top, spacing: 6) {
            LazyVStack(spacing: 6) {
                ForEach(left, id: \.element.id) { idx, rel in
                    RelatedTileView(item: rel, loader: store.imageLoader) {
                        onDrill(relatedItems, idx)
                    }
                }
            }
            LazyVStack(spacing: 6) {
                ForEach(right, id: \.element.id) { idx, rel in
                    RelatedTileView(item: rel, loader: store.imageLoader) {
                        onDrill(relatedItems, idx)
                    }
                }
            }
        }
    }

    private func loadMoreRelated(reset: Bool) async {
        guard !relatedLoading else { return }
        relatedLoading = true
        defer { relatedLoading = false }
        let cursor = reset ? "" : relatedNext
        let res = await store.fetchRelatedItems(source: item.source, rawID: item.rawID, next: cursor)
        if reset {
            relatedItems = res.items.filter { $0.id != item.id }
        } else {
            let seen = Set(relatedItems.map(\.id) + [item.id])
            relatedItems.append(contentsOf: res.items.filter { !seen.contains($0.id) })
        }
        relatedNext = res.next
    }
}

private struct DetailAuthorAvatar: View {
    let url: String
    let name: String
    let loader: GalleryIOSImageLoader
    @Environment(\.colorScheme) private var colorScheme
    @State private var image: UIImage?

    var body: some View {
        let initial = name.trimmingCharacters(in: .whitespacesAndNewlines).first.map { String($0).uppercased() } ?? "P"
        Circle()
            .fill(GalleryIOSPalette.chipFill(for: colorScheme))
            .frame(width: 40, height: 40)
            .overlay {
                if let image {
                    Image(uiImage: image)
                        .resizable()
                        .scaledToFill()
                } else {
                    Text(initial)
                        .font(.subheadline.weight(.semibold))
                        .foregroundStyle(GalleryIOSPalette.secondaryInk(for: colorScheme))
                }
            }
            .clipShape(Circle())
            .task(id: url) {
                guard !url.isEmpty else { return }
                image = await loader.loadImage(rawPath: url, maxPixel: 160)
            }
    }
}

private struct RelatedTileView: View {
    let item: GalleryIOSItem
    let loader: GalleryIOSImageLoader
    let onTap: () -> Void
    @Environment(\.colorScheme) private var colorScheme
    @State private var image: UIImage?

    var body: some View {
        RoundedRectangle(cornerRadius: 12, style: .continuous)
            .fill(GalleryIOSPalette.chipFill(for: colorScheme))
            .aspectRatio(item.aspectRatio, contentMode: .fit)
            .overlay {
                if let image {
                    Image(uiImage: image)
                        .resizable()
                        .scaledToFill()
                }
            }
            .clipShape(RoundedRectangle(cornerRadius: 12, style: .continuous))
            .onTapGesture(perform: onTap)
            .task(id: item.id) {
                let cid = item.cacheID("t", page: 0)
                if let hit = loader.cachedImage(rawPath: item.thumb, cacheID: cid, maxPixel: 480) {
                    image = hit
                    return
                }
                image = await loader.loadImage(rawPath: item.thumb, fallbackPath: item.thumbFallback, cacheID: cid, maxPixel: 480)
            }
    }
}

private struct LightboxItemPage: View {
    let item: GalleryIOSItem
    let page: Int
    let isNearby: Bool
    let isCurrent: Bool
    let loader: GalleryIOSImageLoader
    let onLoadedImageChange: (UIImage?) -> Void
    let onSingleTap: () -> Void
    let onPullChanged: (CGFloat) -> Void
    let onPullEnded: (CGFloat, CGFloat) -> Void

    @Environment(\.colorScheme) private var colorScheme
    @State private var image: UIImage?
    @State private var isLoading: Bool = false
    @State private var didFail: Bool = false
    @State private var retryCount: Int = 0

    var body: some View {
        let primaryInk = GalleryIOSPalette.primaryInk(for: colorScheme)
        let inverseInk = GalleryIOSPalette.inverseInk(for: colorScheme)

        ZStack {
            if let image {
                ZoomableUIImageView(
                    image: image,
                    onSingleTap: onSingleTap,
                    onPullChanged: onPullChanged,
                    onPullEnded: onPullEnded
                )
                .ignoresSafeArea()
            } else if didFail {
                VStack(spacing: 14) {
                    Image(systemName: "photo.badge.exclamationmark")
                        .font(.system(size: 38, weight: .light))
                        .foregroundStyle(primaryInk.opacity(0.6))
                    Text("图片加载失败")
                        .font(.subheadline)
                        .foregroundStyle(primaryInk.opacity(0.75))
                    Button {
                        retryCount += 1
                    } label: {
                        Text("重新加载")
                            .font(.subheadline.weight(.semibold))
                            .foregroundStyle(inverseInk)
                            .padding(.horizontal, 18)
                            .padding(.vertical, 8)
                            .background(primaryInk, in: Capsule())
                    }
                    .buttonStyle(.plain)
                }
                .frame(maxWidth: .infinity, maxHeight: .infinity)
                .contentShape(Rectangle())
                .onTapGesture(perform: onSingleTap)
            } else {
                ProgressView()
                    .tint(primaryInk)
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
                    .contentShape(Rectangle())
                    .onTapGesture(perform: onSingleTap)
            }
        }
        .task(id: "\(item.id)#\(page)#\(isNearby)#\(retryCount)") {
            guard isNearby else {
                image = nil
                isLoading = false
                didFail = false
                return
            }
            didFail = false
            // 先用已缓存缩略图垫底，杜绝点开黑屏闪白
            if image == nil, let placeholder = loader.anyCachedImage(for: item, page: page) {
                image = placeholder
                if isCurrent { onLoadedImageChange(placeholder) }
            }
            let path = item.regularURL(page: page)
            let fb = page == 0 ? item.regularFallback : ""
            let cid = item.cacheID("r", page: page)
            if let cachedHigh = loader.cachedImage(rawPath: path, cacheID: cid, maxPixel: 2400) {
                image = cachedHigh
                if isCurrent { onLoadedImageChange(cachedHigh) }
                isLoading = false
                return
            }
            isLoading = true
            let loaded = await loader.loadImage(rawPath: path, fallbackPath: fb, cacheID: cid, maxPixel: 2400)
            guard !Task.isCancelled else { return }
            isLoading = false
            if let loaded {
                image = loaded
                if isCurrent { onLoadedImageChange(loaded) }
            } else if image == nil {
                didFail = true
            }
        }
        .onChange(of: isNearby) { _, nearby in
            if !nearby {
                image = nil
                isLoading = false
            }
        }
        .onChange(of: isCurrent) { _, active in
            if active {
                onLoadedImageChange(image)
            }
        }
        .onDisappear {
            image = nil
            isLoading = false
        }
    }
}

private struct ZoomableUIImageView: UIViewRepresentable {
    let image: UIImage
    let onSingleTap: () -> Void
    let onPullChanged: (CGFloat) -> Void
    let onPullEnded: (CGFloat, CGFloat) -> Void

    func makeCoordinator() -> Coordinator {
        Coordinator(onSingleTap: onSingleTap, onPullChanged: onPullChanged, onPullEnded: onPullEnded)
    }

    func makeUIView(context: Context) -> UIScrollView {
        let scroll = UIScrollView()
        scroll.delegate = context.coordinator
        scroll.minimumZoomScale = 1.0
        scroll.maximumZoomScale = 4.0
        scroll.showsVerticalScrollIndicator = false
        scroll.showsHorizontalScrollIndicator = false
        scroll.backgroundColor = .clear

        let iv = UIImageView(image: image)
        iv.contentMode = .scaleAspectFit
        iv.translatesAutoresizingMaskIntoConstraints = false
        scroll.addSubview(iv)
        NSLayoutConstraint.activate([
            iv.widthAnchor.constraint(equalTo: scroll.frameLayoutGuide.widthAnchor),
            iv.heightAnchor.constraint(equalTo: scroll.frameLayoutGuide.heightAnchor),
            iv.topAnchor.constraint(equalTo: scroll.contentLayoutGuide.topAnchor),
            iv.bottomAnchor.constraint(equalTo: scroll.contentLayoutGuide.bottomAnchor),
            iv.leadingAnchor.constraint(equalTo: scroll.contentLayoutGuide.leadingAnchor),
            iv.trailingAnchor.constraint(equalTo: scroll.contentLayoutGuide.trailingAnchor),
        ])
        context.coordinator.imageView = iv
        context.coordinator.scrollView = scroll

        let doubleTap = UITapGestureRecognizer(target: context.coordinator, action: #selector(Coordinator.handleDoubleTap(_:)))
        doubleTap.numberOfTapsRequired = 2
        scroll.addGestureRecognizer(doubleTap)

        let singleTap = UITapGestureRecognizer(target: context.coordinator, action: #selector(Coordinator.handleSingleTap))
        singleTap.numberOfTapsRequired = 1
        singleTap.require(toFail: doubleTap)
        scroll.addGestureRecognizer(singleTap)

        let pullPan = UIPanGestureRecognizer(target: context.coordinator, action: #selector(Coordinator.handlePullPan(_:)))
        pullPan.delegate = context.coordinator
        scroll.addGestureRecognizer(pullPan)

        return scroll
    }

    func updateUIView(_ uiView: UIScrollView, context: Context) {
        context.coordinator.onSingleTap = onSingleTap
        context.coordinator.onPullChanged = onPullChanged
        context.coordinator.onPullEnded = onPullEnded
        if context.coordinator.imageView?.image !== image {
            context.coordinator.imageView?.image = image
            if uiView.zoomScale != 1.0 {
                uiView.setZoomScale(1.0, animated: false)
            }
        }
    }

    final class Coordinator: NSObject, UIScrollViewDelegate, UIGestureRecognizerDelegate {
        var onSingleTap: () -> Void
        var onPullChanged: (CGFloat) -> Void
        var onPullEnded: (CGFloat, CGFloat) -> Void
        weak var imageView: UIImageView?
        weak var scrollView: UIScrollView?

        init(
            onSingleTap: @escaping () -> Void,
            onPullChanged: @escaping (CGFloat) -> Void,
            onPullEnded: @escaping (CGFloat, CGFloat) -> Void
        ) {
            self.onSingleTap = onSingleTap
            self.onPullChanged = onPullChanged
            self.onPullEnded = onPullEnded
        }

        func viewForZooming(in scrollView: UIScrollView) -> UIView? { imageView }

        @objc func handleSingleTap() { onSingleTap() }

        @objc func handleDoubleTap(_ gesture: UITapGestureRecognizer) {
            guard let scrollView else { return }
            if scrollView.zoomScale > 1.05 {
                scrollView.setZoomScale(1.0, animated: true)
            } else {
                let pt = gesture.location(in: imageView)
                let size = CGSize(width: scrollView.bounds.width / 2.5, height: scrollView.bounds.height / 2.5)
                let rect = CGRect(x: pt.x - size.width / 2, y: pt.y - size.height / 2, width: size.width, height: size.height)
                scrollView.zoom(to: rect, animated: true)
            }
        }

        func gestureRecognizerShouldBegin(_ gestureRecognizer: UIGestureRecognizer) -> Bool {
            guard let pan = gestureRecognizer as? UIPanGestureRecognizer, let scrollView else { return true }
            guard scrollView.zoomScale <= 1.01 else { return false }
            let vel = pan.velocity(in: scrollView)
            return vel.y > 0 && abs(vel.y) > abs(vel.x) * 1.25
        }

        @objc func handlePullPan(_ gesture: UIPanGestureRecognizer) {
            guard let scrollView else { return }
            let translation = gesture.translation(in: scrollView)
            let velocity = gesture.velocity(in: scrollView)
            switch gesture.state {
            case .began, .changed:
                onPullChanged(max(0, translation.y))
            case .ended, .cancelled, .failed:
                onPullEnded(max(0, translation.y), velocity.y)
            default:
                break
            }
        }
    }
}

import Nuke
import SwiftUI
import UIKit

/// Pure deterministic 3-column PinPix masonry geometry & Y-bucket spatial index (unit-tested for O(1) viewport queries).
struct PinPixMasonryLayoutEngine: Sendable {
    struct ItemLayout: Equatable, Sendable {
        let index: Int
        let id: Int
        let frame: CGRect
    }

    let columns: Int
    let spacing: CGFloat
    let horizontalInset: CGFloat
    let bucketHeight: CGFloat

    private(set) var contentSize: CGSize = .zero
    private(set) var items: [ItemLayout] = []
    private var buckets: [Int: [Int]] = [:]

    init(
        columns: Int = 3,
        spacing: CGFloat = 4,
        horizontalInset: CGFloat = 8,
        bucketHeight: CGFloat = 600
    ) {
        self.columns = max(1, columns)
        self.spacing = spacing
        self.horizontalInset = horizontalInset
        self.bucketHeight = max(100, bucketHeight)
    }

    mutating func compute(
        specs: [(id: Int, aspectRatio: CGFloat)],
        containerWidth: CGFloat,
        topPadding: CGFloat = 0
    ) {
        items.removeAll(keepingCapacity: true)
        buckets.removeAll(keepingCapacity: true)
        let usableWidth = max(1, containerWidth - horizontalInset * 2)
        guard !specs.isEmpty else {
            contentSize = CGSize(width: containerWidth, height: topPadding)
            return
        }
        let colWidth = max(1, (usableWidth - spacing * CGFloat(columns - 1)) / CGFloat(columns))
        var colY = Array(repeating: topPadding, count: columns)
        items.reserveCapacity(specs.count)

        for (idx, spec) in specs.enumerated() {
            var shortest = 0
            for c in 1..<columns where colY[c] < colY[shortest] {
                shortest = c
            }
            let aspect = min(max(spec.aspectRatio, 9.0 / 19.5), 16.0 / 9.0)
            let itemHeight = max(1, (colWidth / aspect).rounded(.toNearestOrAwayFromZero))
            let x = horizontalInset + CGFloat(shortest) * (colWidth + spacing)
            let y = colY[shortest]
            let frame = CGRect(x: x, y: y, width: colWidth, height: itemHeight)
            items.append(ItemLayout(index: idx, id: spec.id, frame: frame))

            let bLo = Int(floor(frame.minY / bucketHeight))
            let bHi = Int(floor(frame.maxY / bucketHeight))
            if bLo <= bHi {
                for b in bLo...bHi {
                    buckets[b, default: []].append(idx)
                }
            }
            colY[shortest] = frame.maxY + spacing
        }

        let maxH = max(topPadding, (colY.max() ?? topPadding) - spacing)
        contentSize = CGSize(width: containerWidth, height: maxH)
    }

    func visibleIndices(in rect: CGRect) -> [Int] {
        let std = rect.standardized
        guard !items.isEmpty, std.height > 0, std.width > 0 else { return [] }
        let bLo = Int(floor(std.minY / bucketHeight))
        let bHi = Int(floor(std.maxY / bucketHeight))
        guard bLo <= bHi else { return [] }
        var seen = Set<Int>()
        var out: [Int] = []
        for b in bLo...bHi {
            guard let list = buckets[b] else { continue }
            for idx in list where seen.insert(idx).inserted {
                if items[idx].frame.intersects(std) {
                    out.append(idx)
                }
            }
        }
        out.sort()
        return out
    }
}

final class PinPixCollectionViewLayout: UICollectionViewLayout {
    struct Spec: Equatable {
        let id: Int
        let aspectRatio: CGFloat
    }

    var specs: [Spec] = [] {
        didSet {
            if specs != oldValue { invalidateLayout() }
        }
    }

    private var engine = PinPixMasonryLayoutEngine(columns: 3, spacing: 4, horizontalInset: 8)
    private var cachedAttributes: [UICollectionViewLayoutAttributes] = []
    private var cachedWidth: CGFloat = 0
    private var cachedSpecs: [Spec] = []

    override var collectionViewContentSize: CGSize {
        engine.contentSize
    }

    override func prepare() {
        super.prepare()
        guard let collectionView else { return }
        let width = collectionView.bounds.width
        guard width > 0 else { return }
        if abs(width - cachedWidth) < 0.5 && specs == cachedSpecs && cachedAttributes.count == specs.count {
            return
        }
        cachedWidth = width
        cachedSpecs = specs
        engine.compute(
            specs: specs.map { ($0.id, $0.aspectRatio) },
            containerWidth: width,
            topPadding: 0
        )
        cachedAttributes = engine.items.map { item in
            let attr = UICollectionViewLayoutAttributes(forCellWith: IndexPath(item: item.index, section: 0))
            attr.frame = item.frame
            return attr
        }
    }

    override func shouldInvalidateLayout(forBoundsChange newBounds: CGRect) -> Bool {
        abs(newBounds.width - cachedWidth) >= 0.5
    }

    override func layoutAttributesForElements(in rect: CGRect) -> [UICollectionViewLayoutAttributes]? {
        engine.visibleIndices(in: rect).map { cachedAttributes[$0] }
    }

    override func layoutAttributesForItem(at indexPath: IndexPath) -> UICollectionViewLayoutAttributes? {
        guard cachedAttributes.indices.contains(indexPath.item) else { return nil }
        return cachedAttributes[indexPath.item]
    }
}

/// 120Hz 零离屏过渡图块：缓存命中 0ms 瞬出、慢网仅纯 GPU opacity 淡入，支持批量整理多选角标。
final class PinPixGalleryCell: UICollectionViewCell {
    static let reuseID = "PinPixGalleryCell"

    private let imageView = UIImageView()
    private let defectContainer = UIView()
    private let defectBadge = UILabel()
    private let coverStarContainer = UIView()
    private let coverStarIcon = UIImageView()
    private let selectionDimView = UIView()
    private let selectionCheck = UIImageView()

    private var boundImageID: Int?
    private var boundURL: URL?
    private var loadTask: Task<Void, Never>?

    override init(frame: CGRect) {
        super.init(frame: frame)
        contentView.backgroundColor = UIColor(YinqiTheme.surfaceSubtle)
        contentView.layer.cornerRadius = 11
        contentView.layer.cornerCurve = .continuous
        contentView.clipsToBounds = true

        imageView.frame = contentView.bounds
        imageView.autoresizingMask = [.flexibleWidth, .flexibleHeight]
        imageView.contentMode = .scaleAspectFill
        imageView.clipsToBounds = true
        contentView.addSubview(imageView)

        selectionDimView.frame = contentView.bounds
        selectionDimView.autoresizingMask = [.flexibleWidth, .flexibleHeight]
        selectionDimView.backgroundColor = UIColor.black.withAlphaComponent(0.26)
        selectionDimView.isHidden = true
        selectionDimView.isUserInteractionEnabled = false
        contentView.addSubview(selectionDimView)

        defectContainer.translatesAutoresizingMaskIntoConstraints = false
        defectContainer.backgroundColor = UIColor(red: 217 / 255, green: 56 / 255, blue: 72 / 255, alpha: 0.92)
        defectContainer.layer.cornerRadius = 7
        defectContainer.layer.cornerCurve = .continuous
        defectContainer.clipsToBounds = true
        defectContainer.isHidden = true
        defectContainer.isUserInteractionEnabled = false

        defectBadge.translatesAutoresizingMaskIntoConstraints = false
        defectBadge.textColor = .white
        defectBadge.font = .systemFont(ofSize: 9.5, weight: .bold)
        defectBadge.lineBreakMode = .byTruncatingTail
        defectContainer.addSubview(defectBadge)
        contentView.addSubview(defectContainer)

        coverStarContainer.translatesAutoresizingMaskIntoConstraints = false
        coverStarContainer.backgroundColor = UIColor.black.withAlphaComponent(0.50)
        coverStarContainer.layer.cornerRadius = 9
        coverStarContainer.layer.cornerCurve = .continuous
        coverStarContainer.clipsToBounds = true
        coverStarContainer.isHidden = true
        coverStarContainer.isUserInteractionEnabled = false

        let symConfig = UIImage.SymbolConfiguration(pointSize: 8.5, weight: .bold)
        coverStarIcon.translatesAutoresizingMaskIntoConstraints = false
        coverStarIcon.image = UIImage(systemName: "star.fill", withConfiguration: symConfig)
        coverStarIcon.tintColor = UIColor(YinqiTheme.amberOnDark)
        coverStarIcon.contentMode = .scaleAspectFit
        coverStarContainer.addSubview(coverStarIcon)
        contentView.addSubview(coverStarContainer)

        selectionCheck.translatesAutoresizingMaskIntoConstraints = false
        selectionCheck.contentMode = .scaleAspectFit
        selectionCheck.isHidden = true
        selectionCheck.isUserInteractionEnabled = false
        contentView.addSubview(selectionCheck)

        NSLayoutConstraint.activate([
            defectBadge.topAnchor.constraint(equalTo: defectContainer.topAnchor, constant: 2.5),
            defectBadge.bottomAnchor.constraint(equalTo: defectContainer.bottomAnchor, constant: -2.5),
            defectBadge.leadingAnchor.constraint(equalTo: defectContainer.leadingAnchor, constant: 6),
            defectBadge.trailingAnchor.constraint(equalTo: defectContainer.trailingAnchor, constant: -6),
            defectContainer.topAnchor.constraint(equalTo: contentView.topAnchor, constant: 6),
            defectContainer.leadingAnchor.constraint(equalTo: contentView.leadingAnchor, constant: 6),
            defectContainer.trailingAnchor.constraint(lessThanOrEqualTo: contentView.trailingAnchor, constant: -28),

            coverStarIcon.topAnchor.constraint(equalTo: coverStarContainer.topAnchor, constant: 4),
            coverStarIcon.bottomAnchor.constraint(equalTo: coverStarContainer.bottomAnchor, constant: -4),
            coverStarIcon.leadingAnchor.constraint(equalTo: coverStarContainer.leadingAnchor, constant: 5),
            coverStarIcon.trailingAnchor.constraint(equalTo: coverStarContainer.trailingAnchor, constant: -5),
            coverStarContainer.trailingAnchor.constraint(equalTo: contentView.trailingAnchor, constant: -6),
            coverStarContainer.bottomAnchor.constraint(equalTo: contentView.bottomAnchor, constant: -6),

            selectionCheck.widthAnchor.constraint(equalToConstant: 22),
            selectionCheck.heightAnchor.constraint(equalToConstant: 22),
            selectionCheck.topAnchor.constraint(equalTo: contentView.topAnchor, constant: 6),
            selectionCheck.trailingAnchor.constraint(equalTo: contentView.trailingAnchor, constant: -6)
        ])

        isAccessibilityElement = true
        accessibilityTraits = .button
    }

    @available(*, unavailable)
    required init?(coder: NSCoder) { fatalError("init(coder:) has not been implemented") }

    override func prepareForReuse() {
        super.prepareForReuse()
        loadTask?.cancel()
        loadTask = nil
        boundImageID = nil
        boundURL = nil
        imageView.layer.removeAllAnimations()
        imageView.layer.opacity = 1
        imageView.image = nil
        selectionDimView.isHidden = true
        selectionCheck.isHidden = true
    }

    func updateSelection(isSelecting: Bool, isSelected: Bool) {
        selectionCheck.isHidden = !isSelecting
        selectionDimView.isHidden = !(isSelecting && isSelected)
        guard isSelecting else { return }
        let cfg = UIImage.SymbolConfiguration(pointSize: 20, weight: .semibold)
        if isSelected {
            selectionCheck.image = UIImage(systemName: "checkmark.circle.fill", withConfiguration: cfg)
            selectionCheck.tintColor = UIColor(YinqiTheme.amberOnDark)
        } else {
            selectionCheck.image = UIImage(systemName: "circle", withConfiguration: cfg)
            selectionCheck.tintColor = UIColor.white.withAlphaComponent(0.86)
        }
    }

    func configure(
        item: SongArtGalleryItem,
        request: ImageRequest?,
        pipeline: ImagePipeline,
        isSelecting: Bool,
        isSelected: Bool
    ) {
        let requestURL = request?.url
        let isSameRenderedImage = boundImageID == item.imageId && boundURL == requestURL && imageView.image != nil
        if !isSameRenderedImage {
            loadTask?.cancel()
            loadTask = nil
        }
        boundImageID = item.imageId
        boundURL = requestURL
        accessibilityLabel = "\(item.title) · \(item.artist)"

        if let firstDefect = item.defectTags.first {
            defectBadge.text = item.defectTags.count > 1 ? "畸形·\(firstDefect)+\(item.defectTags.count - 1)" : "畸形·\(firstDefect)"
            defectContainer.isHidden = false
        } else {
            defectContainer.isHidden = true
        }
        coverStarContainer.isHidden = !(item.isCover == true)
        updateSelection(isSelecting: isSelecting, isSelected: isSelected)

        if isSameRenderedImage {
            return
        }

        guard let request else {
            imageView.image = nil
            return
        }
        if let memCached = pipeline.cache.cachedImage(for: request, caches: [.memory])?.image {
            imageView.layer.removeAllAnimations()
            imageView.layer.opacity = 1
            imageView.image = memCached
            return
        }
        imageView.image = nil
        let targetID = item.imageId
        let startTime = CACurrentMediaTime()
        loadTask = Task { [weak self] in
            guard let img = try? await pipeline.image(for: request) else { return }
            guard !Task.isCancelled else { return }
            let elapsed = CACurrentMediaTime() - startTime
            await MainActor.run {
                guard let self, self.boundImageID == targetID else { return }
                self.imageView.image = img
                // 磁盘秒命中（<24ms）直接瞬出零动画；网络慢加载仅走纯 GPU opacity，绝不用 UIView.transition 截图混合
                if elapsed >= 0.024 {
                    let anim = CABasicAnimation(keyPath: "opacity")
                    anim.fromValue = 0.0
                    anim.toValue = 1.0
                    anim.duration = 0.11
                    anim.timingFunction = CAMediaTimingFunction(name: .easeOut)
                    self.imageView.layer.add(anim, forKey: "fadeIn")
                }
                self.imageView.layer.opacity = 1
            }
        }
    }
}

enum PinPixGalleryContextAction {
    case play
    case pinCover
    case markDefect
    case toggleLike
    case saveToPhotos
    case toggleArchive
    case delete
}

struct PinPixMasonryCollectionView: UIViewRepresentable {
    let items: [SongArtGalleryItem]
    let hasMore: Bool
    let isLoadingMore: Bool
    let resetScrollToken: String
    let isSelecting: Bool
    let selectedIDs: Set<Int>
    let pipeline: ImagePipeline
    let http: MusicHTTP
    let aspectRatioForItem: (SongArtGalleryItem) -> CGFloat
    let onSelect: (SongArtGalleryItem) -> Void
    let onToggleBatchSelect: (SongArtGalleryItem) -> Void
    let onRefresh: () async -> Void
    let onNearEnd: () -> Void
    let onContextAction: (SongArtGalleryItem, PinPixGalleryContextAction) -> Void

    func makeCoordinator() -> Coordinator {
        Coordinator(parent: self)
    }

    func makeUIView(context: Context) -> UICollectionView {
        let layout = PinPixCollectionViewLayout()
        let collectionView = UICollectionView(frame: .zero, collectionViewLayout: layout)
        collectionView.backgroundColor = .clear
        collectionView.alwaysBounceVertical = true
        collectionView.showsVerticalScrollIndicator = false
        collectionView.contentInset = UIEdgeInsets(top: 6, left: 0, bottom: 120, right: 0)
        collectionView.register(PinPixGalleryCell.self, forCellWithReuseIdentifier: PinPixGalleryCell.reuseID)
        collectionView.delegate = context.coordinator
        collectionView.prefetchDataSource = context.coordinator
        collectionView.isPrefetchingEnabled = true

        let refreshControl = UIRefreshControl()
        refreshControl.addTarget(context.coordinator, action: #selector(Coordinator.handleRefresh(_:)), for: .valueChanged)
        collectionView.refreshControl = refreshControl

        context.coordinator.configure(collectionView: collectionView, layout: layout)
        context.coordinator.apply(
            items: items,
            resetScrollToken: resetScrollToken,
            isSelecting: isSelecting,
            selectedIDs: selectedIDs,
            animated: false
        )
        return collectionView
    }

    func updateUIView(_ uiView: UICollectionView, context: Context) {
        context.coordinator.parent = self
        context.coordinator.apply(
            items: items,
            resetScrollToken: resetScrollToken,
            isSelecting: isSelecting,
            selectedIDs: selectedIDs,
            animated: false
        )
    }

    @MainActor
    final class Coordinator: NSObject, UICollectionViewDelegate, UICollectionViewDataSourcePrefetching {
        var parent: PinPixMasonryCollectionView
        private weak var collectionView: UICollectionView?
        private weak var layout: PinPixCollectionViewLayout?
        private var dataSource: UICollectionViewDiffableDataSource<Int, Int>?
        private let prefetcher: ImagePrefetcher
        private var orderedItems: [SongArtGalleryItem] = []
        private var itemsByID: [Int: SongArtGalleryItem] = [:]
        private var lastPaginationCount: Int = -1
        private var lastResetScrollToken: String
        private var lastIsSelecting: Bool = false
        private var lastSelectedIDs: Set<Int> = []

        init(parent: PinPixMasonryCollectionView) {
            self.parent = parent
            self.lastResetScrollToken = parent.resetScrollToken
            self.prefetcher = ImagePrefetcher(
                pipeline: parent.pipeline,
                destination: .memoryCache,
                maxConcurrentRequestCount: 4
            )
            super.init()
        }

        func configure(collectionView: UICollectionView, layout: PinPixCollectionViewLayout) {
            self.collectionView = collectionView
            self.layout = layout

            dataSource = UICollectionViewDiffableDataSource<Int, Int>(
                collectionView: collectionView
            ) { [weak self] cv, indexPath, imageID in
                guard let cell = cv.dequeueReusableCell(
                    withReuseIdentifier: PinPixGalleryCell.reuseID,
                    for: indexPath
                ) as? PinPixGalleryCell,
                      let self,
                      let item = self.itemsByID[imageID] else {
                    return UICollectionViewCell()
                }
                let req = self.makeImageRequest(for: item, at: indexPath)
                cell.configure(
                    item: item,
                    request: req,
                    pipeline: self.parent.pipeline,
                    isSelecting: self.lastIsSelecting,
                    isSelected: self.lastSelectedIDs.contains(imageID)
                )
                return cell
            }
        }

        func apply(
            items: [SongArtGalleryItem],
            resetScrollToken: String,
            isSelecting: Bool,
            selectedIDs: Set<Int>,
            animated: Bool
        ) {
            let filterChanged = resetScrollToken != lastResetScrollToken
            let selectionChanged = (isSelecting != lastIsSelecting) || (selectedIDs != lastSelectedIDs)
            lastIsSelecting = isSelecting
            lastSelectedIDs = selectedIDs

            if filterChanged {
                lastResetScrollToken = resetScrollToken
                prefetcher.stopPrefetching()
                lastPaginationCount = -1
            }

            // 快速路径：数据未变时绝不触发 O(N) 布局与 diff，仅在多选变化时 O(可见数) 原地更新角标
            if items == orderedItems {
                if selectionChanged, let cv = collectionView, let ds = dataSource {
                    for indexPath in cv.indexPathsForVisibleItems {
                        if let cell = cv.cellForItem(at: indexPath) as? PinPixGalleryCell,
                           let id = ds.itemIdentifier(for: indexPath) {
                            cell.updateSelection(isSelecting: isSelecting, isSelected: selectedIDs.contains(id))
                        }
                    }
                }
                if filterChanged, let cv = collectionView {
                    cv.setContentOffset(CGPoint(x: 0, y: -cv.adjustedContentInset.top), animated: false)
                }
                return
            }

            let oldByID = itemsByID
            orderedItems = items
            var nextByID: [Int: SongArtGalleryItem] = Dictionary(minimumCapacity: items.count)
            var uniqueIDs: [Int] = []
            uniqueIDs.reserveCapacity(items.count)
            for item in items where nextByID[item.imageId] == nil {
                nextByID[item.imageId] = item
                uniqueIDs.append(item.imageId)
            }
            itemsByID = nextByID
            if items.count != lastPaginationCount {
                lastPaginationCount = -1
            }

            layout?.specs = uniqueIDs.compactMap { id in
                guard let item = nextByID[id] else { return nil }
                return PinPixCollectionViewLayout.Spec(
                    id: id,
                    aspectRatio: parent.aspectRatioForItem(item)
                )
            }

            var snapshot = NSDiffableDataSourceSnapshot<Int, Int>()
            snapshot.appendSections([0])
            snapshot.appendItems(uniqueIDs, toSection: 0)
            let changedIDs = uniqueIDs.filter { id in
                guard let prev = oldByID[id], let cur = nextByID[id] else { return false }
                return prev != cur
            }
            if !changedIDs.isEmpty {
                snapshot.reconfigureItems(changedIDs)
            }
            dataSource?.apply(snapshot, animatingDifferences: animated)
            if selectionChanged, let cv = collectionView, let ds = dataSource {
                for indexPath in cv.indexPathsForVisibleItems {
                    if let cell = cv.cellForItem(at: indexPath) as? PinPixGalleryCell,
                       let id = ds.itemIdentifier(for: indexPath) {
                        cell.updateSelection(isSelecting: isSelecting, isSelected: selectedIDs.contains(id))
                    }
                }
            }
            if filterChanged, let cv = collectionView {
                cv.setContentOffset(CGPoint(x: 0, y: -cv.adjustedContentInset.top), animated: false)
            }
        }

        private func makeImageRequest(for item: SongArtGalleryItem, at indexPath: IndexPath) -> ImageRequest? {
            guard let url = parent.http.absoluteURL(path: item.thumbUrl ?? item.url) else { return nil }
            let scale = max(2.0, collectionView?.traitCollection.displayScale ?? 3.0)
            let boundsWidth = max(320.0, collectionView?.bounds.width ?? 390.0)
            let fallbackWidth = max(80.0, (boundsWidth - 16.0 - 8.0) / 3.0)
            let aspect = min(max(parent.aspectRatioForItem(item), 9.0 / 19.5), 16.0 / 9.0)
            let fallbackHeight = max(1.0, (fallbackWidth / aspect).rounded(.toNearestOrAwayFromZero))
            let frameSize = layout?.layoutAttributesForItem(at: indexPath)?.frame.size
                ?? CGSize(width: fallbackWidth, height: fallbackHeight)
            // 按 64px 分桶，避免微像素抖动击穿 Nuke 内存与磁盘缓存
            let bucketW = max(128.0, ceil((frameSize.width * scale) / 64.0) * 64.0)
            let bucketH = max(128.0, ceil((frameSize.height * scale) / 64.0) * 64.0)
            return ImageRequest(
                url: url,
                processors: [.resize(size: CGSize(width: bucketW, height: bucketH), unit: .pixels, contentMode: .aspectFill)]
            )
        }

        @objc func handleRefresh(_ sender: UIRefreshControl) {
            Task { @MainActor in
                await parent.onRefresh()
                sender.endRefreshing()
            }
        }

        func collectionView(_ collectionView: UICollectionView, didSelectItemAt indexPath: IndexPath) {
            guard let id = dataSource?.itemIdentifier(for: indexPath),
                  let item = itemsByID[id] else { return }
            if lastIsSelecting {
                parent.onToggleBatchSelect(item)
            } else {
                parent.onSelect(item)
            }
        }

        func collectionView(
            _ collectionView: UICollectionView,
            willDisplay cell: UICollectionViewCell,
            forItemAt indexPath: IndexPath
        ) {
            let total = orderedItems.count
            guard parent.hasMore,
                  !parent.isLoadingMore,
                  total > 0,
                  indexPath.item >= max(0, total - 12),
                  lastPaginationCount != total else { return }
            lastPaginationCount = total
            parent.onNearEnd()
        }

        func collectionView(_ collectionView: UICollectionView, prefetchItemsAt indexPaths: [IndexPath]) {
            let requests: [ImageRequest] = indexPaths.compactMap { indexPath in
                guard let id = dataSource?.itemIdentifier(for: indexPath),
                      let item = itemsByID[id] else { return nil }
                return makeImageRequest(for: item, at: indexPath)
            }
            if !requests.isEmpty {
                prefetcher.startPrefetching(with: requests)
            }
        }

        func collectionView(_ collectionView: UICollectionView, cancelPrefetchingForItemsAt indexPaths: [IndexPath]) {
            let requests: [ImageRequest] = indexPaths.compactMap { indexPath in
                guard let id = dataSource?.itemIdentifier(for: indexPath),
                      let item = itemsByID[id] else { return nil }
                return makeImageRequest(for: item, at: indexPath)
            }
            if !requests.isEmpty {
                prefetcher.stopPrefetching(with: requests)
            }
        }

        func collectionView(
            _ collectionView: UICollectionView,
            contextMenuConfigurationForItemAt indexPath: IndexPath,
            point: CGPoint
        ) -> UIContextMenuConfiguration? {
            guard !lastIsSelecting,
                  let id = dataSource?.itemIdentifier(for: indexPath),
                  let item = itemsByID[id] else { return nil }
            let isCover = item.isCover == true
            let isArchived = item.archived == true
            return UIContextMenuConfiguration(identifier: NSNumber(value: id), previewProvider: nil) { [weak self] _ in
                guard let self else { return nil }
                let play = UIAction(title: "听这首歌", image: UIImage(systemName: "play.fill")) { _ in
                    self.parent.onContextAction(item, .play)
                }
                let pin = UIAction(
                    title: isCover ? "已为主封面" : "设为主封面",
                    image: UIImage(systemName: isCover ? "star.circle.fill" : "star.circle")
                ) { _ in
                    self.parent.onContextAction(item, .pinCover)
                }
                let defect = UIAction(
                    title: item.defectTags.isEmpty ? "评价 / 标畸形" : "已标畸形（\(item.defectTags.count)）",
                    image: UIImage(systemName: item.defectTags.isEmpty ? "flag" : "flag.fill")
                ) { _ in
                    self.parent.onContextAction(item, .markDefect)
                }
                let like = UIAction(
                    title: item.starred ? "取消喜欢画风" : "喜欢这张画风",
                    image: UIImage(systemName: item.starred ? "heart.fill" : "heart")
                ) { _ in
                    self.parent.onContextAction(item, .toggleLike)
                }
                let save = UIAction(title: "存到相册", image: UIImage(systemName: "square.and.arrow.down")) { _ in
                    self.parent.onContextAction(item, .saveToPhotos)
                }
                let archive = UIAction(
                    title: isArchived ? "恢复显示" : "归档隐藏",
                    image: UIImage(systemName: isArchived ? "eye" : "eye.slash")
                ) { _ in
                    self.parent.onContextAction(item, .toggleArchive)
                }
                let del = UIAction(
                    title: "删除",
                    image: UIImage(systemName: "trash"),
                    attributes: .destructive
                ) { _ in
                    self.parent.onContextAction(item, .delete)
                }
                return UIMenu(children: [play, pin, defect, like, save, archive, UIMenu(options: .displayInline, children: [del])])
            }
        }
    }
}

// MARK: - Native 120Hz Pinch & Double-Tap Zoomable Lightbox Canvas

final class ZoomableScrollView: UIScrollView {
    var onLayoutSubviews: (() -> Void)?

    override func layoutSubviews() {
        super.layoutSubviews()
        onLayoutSubviews?()
    }
}

/// 原生 UIKit `UIScrollView` 缩放画布：支持 1×~4× 双指无极缩放检查手指/五官畸形、双击 2.4× 放大/复位、
/// 屏幕像素级后台解码，绝不阻塞主线程或与翻页/下拉关闭手势打架。
struct ZoomableLightboxImageView: UIViewRepresentable {
    let thumbURL: URL?
    let fullURL: URL?
    let pipeline: ImagePipeline
    let isActive: Bool
    let onSingleTap: () -> Void
    let onZoomChange: (Bool) -> Void

    func makeCoordinator() -> Coordinator {
        Coordinator(onSingleTap: onSingleTap, onZoomChange: onZoomChange)
    }

    func makeUIView(context: Context) -> ZoomableScrollView {
        let scroll = ZoomableScrollView()
        scroll.backgroundColor = .clear
        scroll.minimumZoomScale = 1.0
        scroll.maximumZoomScale = 4.0
        scroll.bouncesZoom = true
        scroll.showsHorizontalScrollIndicator = false
        scroll.showsVerticalScrollIndicator = false
        scroll.contentInsetAdjustmentBehavior = .never
        scroll.delegate = context.coordinator

        let imgView = UIImageView()
        imgView.contentMode = .scaleAspectFit
        imgView.clipsToBounds = true
        imgView.isUserInteractionEnabled = true
        scroll.addSubview(imgView)

        let doubleTap = UITapGestureRecognizer(target: context.coordinator, action: #selector(Coordinator.handleDoubleTap(_:)))
        doubleTap.numberOfTapsRequired = 2
        scroll.addGestureRecognizer(doubleTap)

        let singleTap = UITapGestureRecognizer(target: context.coordinator, action: #selector(Coordinator.handleSingleTap(_:)))
        singleTap.numberOfTapsRequired = 1
        singleTap.require(toFail: doubleTap)
        scroll.addGestureRecognizer(singleTap)

        let coordinator = context.coordinator
        coordinator.scrollView = scroll
        coordinator.imageView = imgView
        scroll.onLayoutSubviews = { [weak coordinator] in
            coordinator?.updateLayoutIfNeeded()
        }
        coordinator.load(thumbURL: thumbURL, fullURL: fullURL, pipeline: pipeline)
        return scroll
    }

    func updateUIView(_ uiView: ZoomableScrollView, context: Context) {
        context.coordinator.onSingleTap = onSingleTap
        context.coordinator.onZoomChange = onZoomChange
        if !isActive {
            context.coordinator.resetZoomIfInactive()
        }
        context.coordinator.updateLayoutIfNeeded()
        context.coordinator.load(thumbURL: thumbURL, fullURL: fullURL, pipeline: pipeline)
    }

    static func dismantleUIView(_ uiView: ZoomableScrollView, coordinator: Coordinator) {
        uiView.onLayoutSubviews = nil
        coordinator.cancelLoad()
    }

    @MainActor
    final class Coordinator: NSObject, UIScrollViewDelegate {
        var onSingleTap: () -> Void
        var onZoomChange: (Bool) -> Void
        weak var scrollView: UIScrollView?
        weak var imageView: UIImageView?

        private var loadedFullURL: URL?
        private var loadTask: Task<Void, Never>?
        private var lastBoundsSize: CGSize = .zero
        private var reportedZoomed: Bool = false

        init(onSingleTap: @escaping () -> Void, onZoomChange: @escaping (Bool) -> Void) {
            self.onSingleTap = onSingleTap
            self.onZoomChange = onZoomChange
        }

        func cancelLoad() {
            loadTask?.cancel()
            loadTask = nil
        }

        func resetZoomIfInactive() {
            guard let scroll = scrollView else { return }
            if scroll.zoomScale > 1.02 {
                scroll.setZoomScale(1.0, animated: false)
                centerContent()
            }
            notifyZoom(false)
        }

        func load(thumbURL: URL?, fullURL: URL?, pipeline: ImagePipeline) {
            let targetURL = fullURL ?? thumbURL
            if loadedFullURL == targetURL, imageView?.image != nil {
                return
            }
            loadedFullURL = targetURL
            loadTask?.cancel()
            loadTask = nil

            guard let targetURL else {
                imageView?.image = nil
                return
            }

            let screenBounds = scrollView?.window?.windowScene?.screen.bounds ?? CGRect(x: 0, y: 0, width: 430, height: 932)
            let displayScale = max(2.0, scrollView?.traitCollection.displayScale ?? 3.0)
            let screenMaxPx = max(screenBounds.width, screenBounds.height) * displayScale * 1.6
            let fullReq = ImageRequest(
                url: targetURL,
                processors: [.resize(size: CGSize(width: screenMaxPx, height: screenMaxPx), unit: .pixels, contentMode: .aspectFit, upscale: false)]
            )

            // 先秒垫内存已有缩略图，零黑屏闪烁
            if let thumbURL {
                let rawThumbReq = ImageRequest(url: thumbURL)
                if let cachedThumb = pipeline.cache.cachedImage(for: rawThumbReq, caches: [.memory])?.image {
                    setImage(cachedThumb, resetZoom: true)
                }
            }
            if let cachedFull = pipeline.cache.cachedImage(for: fullReq, caches: [.memory])?.image {
                setImage(cachedFull, resetZoom: true)
                return
            }

            loadTask = Task { [weak self] in
                if let thumbURL, thumbURL != targetURL {
                    if let tImg = try? await pipeline.image(for: ImageRequest(url: thumbURL)), !Task.isCancelled {
                        await MainActor.run {
                            guard let self, self.loadedFullURL == targetURL, self.imageView?.image == nil else { return }
                            self.setImage(tImg, resetZoom: true)
                        }
                    }
                }
                guard let img = try? await pipeline.image(for: fullReq), !Task.isCancelled else { return }
                await MainActor.run {
                    guard let self, self.loadedFullURL == targetURL else { return }
                    self.setImage(img, resetZoom: false)
                }
            }
        }

        private func setImage(_ image: UIImage, resetZoom: Bool) {
            guard let scroll = scrollView, let imgView = imageView else { return }
            if !resetZoom && scroll.zoomScale > 1.02 && imgView.frame.size.width > 1 && imgView.frame.size.height > 1 {
                imgView.image = image
                return
            }
            imgView.image = image
            if resetZoom && scroll.zoomScale != 1.0 {
                scroll.setZoomScale(1.0, animated: false)
            }
            lastBoundsSize = .zero
            updateLayoutIfNeeded()
        }

        func updateLayoutIfNeeded() {
            guard let scroll = scrollView, let imgView = imageView else { return }
            let bounds = scroll.bounds.size
            guard bounds.width > 1, bounds.height > 1 else { return }
            guard abs(bounds.width - lastBoundsSize.width) > 0.5 || abs(bounds.height - lastBoundsSize.height) > 0.5 else {
                centerContent()
                return
            }
            lastBoundsSize = bounds
            scroll.zoomScale = 1.0
            let imgSize = imgView.image?.size ?? bounds
            let scale = min(bounds.width / max(1, imgSize.width), bounds.height / max(1, imgSize.height))
            let fitted = CGSize(
                width: max(1, (imgSize.width * scale).rounded(.toNearestOrAwayFromZero)),
                height: max(1, (imgSize.height * scale).rounded(.toNearestOrAwayFromZero))
            )
            imgView.frame = CGRect(origin: .zero, size: fitted)
            scroll.contentSize = fitted
            centerContent()
            notifyZoom(false)
        }

        private func centerContent() {
            guard let scroll = scrollView, let imgView = imageView else { return }
            let bounds = scroll.bounds.size
            let content = imgView.frame.size
            let insetX = max(0, (bounds.width - content.width) * 0.5)
            let insetY = max(0, (bounds.height - content.height) * 0.5)
            scroll.contentInset = UIEdgeInsets(top: insetY, left: insetX, bottom: insetY, right: insetX)
        }

        private func notifyZoom(_ zoomed: Bool) {
            if reportedZoomed != zoomed {
                reportedZoomed = zoomed
                onZoomChange(zoomed)
            }
        }

        func viewForZooming(in scrollView: UIScrollView) -> UIView? {
            imageView
        }

        func scrollViewDidZoom(_ scrollView: UIScrollView) {
            centerContent()
            notifyZoom(scrollView.zoomScale > 1.02)
        }

        @objc func handleSingleTap(_ gesture: UITapGestureRecognizer) {
            onSingleTap()
        }

        @objc func handleDoubleTap(_ gesture: UITapGestureRecognizer) {
            guard let scroll = scrollView, let imgView = imageView else { return }
            if scroll.zoomScale > 1.05 {
                scroll.setZoomScale(1.0, animated: true)
            } else {
                let point = gesture.location(in: imgView)
                let targetScale: CGFloat = 2.4
                let w = scroll.bounds.width / targetScale
                let h = scroll.bounds.height / targetScale
                let rect = CGRect(x: point.x - w * 0.5, y: point.y - h * 0.5, width: w, height: h)
                scroll.zoom(to: rect, animated: true)
            }
        }
    }
}

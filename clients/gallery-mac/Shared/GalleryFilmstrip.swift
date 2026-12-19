import AppKit

// 大图底下的缩略图条：多图作品的各页排成一排，当前页亮着，点哪张跳哪张。
// JHenTai 的阅读菜单和系统「照片」的大图底下都有这一条；做法照 KeiPix 的缩略图条
// （hosizoraru/KeiPix，Apache-2.0，Support/NativeReaderFilmstripCollectionView.swift）：
// 系统的集合视图 + 流式布局 + 系统的差量数据源，自己不算位置、不管复用。
// 和它不同的两处：它是竖着的侧栏、格子里嵌 SwiftUI；这里横着放在底下，格子直接是一层图。

@objc(HKFilmCell)
final class FilmCell: NSCollectionViewItem {
    static let id = NSUserInterfaceItemIdentifier("film")
    private var task: Task<Void, Never>?

    override func loadView() {
        let v = NSView()
        v.wantsLayer = true
        v.layer?.cornerRadius = 6
        v.layer?.cornerCurve = .continuous
        v.layer?.masksToBounds = true
        v.layer?.contentsGravity = .resizeAspectFill
        v.layer?.backgroundColor = GalleryTheme.tilePlaceholder.cgColor
        v.layer?.borderColor = GalleryTheme.textPrimary.cgColor
        view = v
    }

    func configure(path: String, current: Bool) {
        view.layer?.backgroundColor = GalleryTheme.tilePlaceholder.cgColor
        view.layer?.borderColor = GalleryTheme.textPrimary.cgColor
        setCurrent(current)
        task?.cancel()
        if let hit = GalleryImages.shared.anyCached(path) { view.layer?.contents = hit; return }
        view.layer?.contents = nil
        task = Task { @MainActor [weak self] in
            let img = await GalleryImages.shared.load(path, maxPixel: 240)
            guard let self, let img, !Task.isCancelled else { return }
            self.view.layer?.contents = img
        }
    }

    /// 当前页：不透明、白边；其余压暗（靠亮度区分，不加颜色）
    func setCurrent(_ on: Bool) {
        view.layer?.borderWidth = on ? 2 : 0
        view.alphaValue = on ? 1 : 0.5
    }

    override func prepareForReuse() {
        super.prepareForReuse()
        task?.cancel(); task = nil
        view.layer?.contents = nil
    }
}

/// 不抢键盘：点缩略图之后方向键还是归大图
@objc(HKFilmCollectionView)
final class FilmCollectionView: NSCollectionView {
    override var acceptsFirstResponder: Bool { false }
}

final class ReaderFilmstrip: NSView, NSCollectionViewDelegate {
    var onSelect: ((Int) -> Void)?
    var onActivity: (() -> Void)?
    static let height: CGFloat = 64
    private static let itemSize = NSSize(width: 44, height: 60)

    private let scroll = NSScrollView()
    private let collection = FilmCollectionView()
    private var source: NSCollectionViewDiffableDataSource<Int, String>!
    private var paths: [String] = []
    private var itemKey = ""
    private(set) var current = 0

    override init(frame: NSRect) {
        super.init(frame: frame)
        let flow = NSCollectionViewFlowLayout()
        flow.scrollDirection = .horizontal
        flow.itemSize = Self.itemSize
        flow.minimumLineSpacing = 6
        flow.minimumInteritemSpacing = 6
        flow.sectionInset = NSEdgeInsets(top: 2, left: 8, bottom: 2, right: 8)
        collection.collectionViewLayout = flow
        collection.register(FilmCell.self, forItemWithIdentifier: FilmCell.id)
        collection.isSelectable = true
        collection.allowsMultipleSelection = false
        collection.backgroundColors = [.clear]
        collection.delegate = self
        source = NSCollectionViewDiffableDataSource<Int, String>(collectionView: collection) { [weak self] cv, indexPath, _ in
            let cell = cv.makeItem(withIdentifier: FilmCell.id, for: indexPath)
            if let self, let film = cell as? FilmCell, indexPath.item < self.paths.count {
                film.configure(path: self.paths[indexPath.item], current: indexPath.item == self.current)
            }
            return cell
        }
        scroll.documentView = collection
        scroll.drawsBackground = false
        scroll.borderType = .noBorder
        scroll.hasHorizontalScroller = false
        scroll.hasVerticalScroller = false
        scroll.verticalScrollElasticity = .none
        scroll.autoresizingMask = [.width, .height]
        scroll.frame = bounds
        addSubview(scroll)
    }
    required init?(coder: NSCoder) { fatalError() }

    /// 换了一件作品：整条换掉
    func show(_ it: GalleryItem, page: Int) {
        guard it.key != itemKey else { select(page); return }
        itemKey = it.key
        paths = (0..<it.pageCount).map { it.thumbURL(page: $0) }
        current = page
        var snap = NSDiffableDataSourceSnapshot<Int, String>()
        snap.appendSections([0])
        snap.appendItems(paths.indices.map { "\(it.key)#\($0)" })
        source.apply(snap, animatingDifferences: false)
        centerIfShort()
        reveal(animated: false)
    }

    /// 页少、一条放得下时居中摆
    private func centerIfShort() {
        guard let flow = collection.collectionViewLayout as? NSCollectionViewFlowLayout else { return }
        let n = CGFloat(paths.count)
        let content = n * Self.itemSize.width + max(0, n - 1) * flow.minimumLineSpacing
        let side = max(8, (bounds.width - content) / 2)
        if abs(flow.sectionInset.left - side) > 0.5 {
            flow.sectionInset = NSEdgeInsets(top: 2, left: side, bottom: 2, right: side)
            flow.invalidateLayout()
        }
    }

    override func layout() {
        super.layout()
        centerIfShort()
    }

    func select(_ page: Int) {
        guard page != current, page >= 0, page < paths.count else { return }
        let old = current
        current = page
        (collection.item(at: IndexPath(item: old, section: 0)) as? FilmCell)?.setCurrent(false)
        (collection.item(at: IndexPath(item: page, section: 0)) as? FilmCell)?.setCurrent(true)
        reveal(animated: true)
    }

    /// 把当前页挪到条的中间
    private func reveal(animated: Bool) {
        guard current < paths.count else { return }
        collection.layoutSubtreeIfNeeded()
        let ip: Set<IndexPath> = [IndexPath(item: current, section: 0)]
        if animated {
            NSAnimationContext.runAnimationGroup { ctx in
                ctx.duration = GalleryMotion.move
                ctx.allowsImplicitAnimation = true
                collection.animator().scrollToItems(at: ip, scrollPosition: .centeredHorizontally)
            }
        } else {
            collection.scrollToItems(at: ip, scrollPosition: .centeredHorizontally)
        }
    }

    func collectionView(_ collectionView: NSCollectionView, didSelectItemsAt indexPaths: Set<IndexPath>) {
        collectionView.deselectAll(nil)
        if let i = indexPaths.first?.item { onSelect?(i) }
    }

    // 竖着滚 = 横着走（鼠标滚轮）
    override func scrollWheel(with event: NSEvent) {
        onActivity?()
        if event.phase == [] && event.momentumPhase == [] && abs(event.scrollingDeltaY) > abs(event.scrollingDeltaX) {
            var o = scroll.contentView.bounds.origin
            o.x -= event.scrollingDeltaY * (event.hasPreciseScrollingDeltas ? 1 : 30)
            o.x = min(max(0, o.x), max(0, collection.frame.width - scroll.contentView.bounds.width))
            scroll.contentView.setBoundsOrigin(o)
            scroll.reflectScrolledClipView(scroll.contentView)
        } else {
            super.scrollWheel(with: event)
        }
    }

    var testState: String { "缩略图 \(paths.count) 张 当前第 \(current + 1) 张" }
}

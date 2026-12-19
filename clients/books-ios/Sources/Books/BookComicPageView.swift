import SwiftUI
import UIKit

/// 原生缩放容器（结合 Aidoku ZoomableScrollView 居中与 iOS 27 软边缘，集成气泡 OCR 叠加交互）。
final class CenteringZoomScrollView: UIScrollView {
    weak var zoomTargetView: UIView?

    override init(frame: CGRect) {
        super.init(frame: frame)
        minimumZoomScale = 1.0
        maximumZoomScale = 5.0
        bouncesZoom = true
        showsVerticalScrollIndicator = false
        showsHorizontalScrollIndicator = false
        backgroundColor = .clear
        insetsLayoutMarginsFromSafeArea = false
        contentInsetAdjustmentBehavior = .never
        bounces = false
        if #available(iOS 27.0, *) {
            topEdgeEffect.style = .soft
            bottomEdgeEffect.style = .soft
        }
    }

    required init?(coder: NSCoder) { fatalError("init(coder:) has not been implemented") }

    override func layoutSubviews() {
        super.layoutSubviews()
        centerZoomTarget()
    }

    func centerZoomTarget() {
        guard let target = zoomTargetView else { return }
        let boundsSize = bounds.size
        var frameToCenter = target.frame
        frameToCenter.origin.x = frameToCenter.size.width < boundsSize.width
            ? (boundsSize.width - frameToCenter.size.width) / 2
            : 0
        frameToCenter.origin.y = frameToCenter.size.height < boundsSize.height
            ? (boundsSize.height - frameToCenter.size.height) / 2
            : 0
        target.frame = frameToCenter
    }
}

struct ZoomableComicPageView: UIViewRepresentable {
    let image: UIImage?
    var doubleTapZoomEnabled: Bool = true
    var ocrOverlays: [ComicTextRecognizer.ParagraphOverlay] = []
    var ocrOverlayEnabled: Bool = false
    var languageHint: String = "ja"
    var pageLabel: String = ""
    var onImageBoundsReady: ((CGSize) -> Void)? = nil
    var onLookupPayload: ((ComicBubbleLookupPayload) -> Void)? = nil
    var onZoneTap: (Int) -> Void // -1: left, 0: center, 1: right

    func makeCoordinator() -> Coordinator {
        Coordinator(onZoneTap: onZoneTap, onImageBoundsReady: onImageBoundsReady, onLookupPayload: onLookupPayload)
    }

    func makeUIView(context: Context) -> UIScrollView {
        let scroll = CenteringZoomScrollView()
        scroll.delegate = context.coordinator
        scroll.panGestureRecognizer.isEnabled = false

        let imageView = UIImageView()
        imageView.contentMode = .scaleAspectFit
        imageView.isUserInteractionEnabled = true
        imageView.frame = CGRect(origin: .zero, size: scroll.bounds.size)
        imageView.autoresizingMask = [.flexibleWidth, .flexibleHeight]
        scroll.addSubview(imageView)
        scroll.zoomTargetView = imageView

        let pass = ComicBubbleOverlayPassthroughView()
        pass.frame = imageView.bounds
        pass.autoresizingMask = [.flexibleWidth, .flexibleHeight]
        imageView.addSubview(pass)

        let doubleTap = UITapGestureRecognizer(target: context.coordinator, action: #selector(Coordinator.handleDoubleTap(_:)))
        doubleTap.numberOfTapsRequired = 2
        scroll.addGestureRecognizer(doubleTap)

        let singleTap = UITapGestureRecognizer(target: context.coordinator, action: #selector(Coordinator.handleSingleTap(_:)))
        singleTap.numberOfTapsRequired = 1
        singleTap.delegate = context.coordinator
        scroll.addGestureRecognizer(singleTap)

        context.coordinator.scrollView = scroll
        context.coordinator.imageView = imageView
        context.coordinator.singleTapRecognizer = singleTap
        context.coordinator.doubleTapRecognizer = doubleTap
        context.coordinator.overlayCtrl.containerView = pass
        context.coordinator.doubleTapEnabled = doubleTapZoomEnabled
        doubleTap.isEnabled = doubleTapZoomEnabled
        imageView.image = image
        return scroll
    }

    func updateUIView(_ uiView: UIScrollView, context: Context) {
        guard let scroll = uiView as? CenteringZoomScrollView else { return }
        context.coordinator.onZoneTap = onZoneTap
        context.coordinator.onImageBoundsReady = onImageBoundsReady
        context.coordinator.onLookupPayload = onLookupPayload
        context.coordinator.doubleTapEnabled = doubleTapZoomEnabled
        context.coordinator.doubleTapRecognizer?.isEnabled = doubleTapZoomEnabled

        if let iv = context.coordinator.imageView {
            if iv.image !== image {
                iv.image = image
                if scroll.zoomScale != 1.0 {
                    scroll.setZoomScale(1.0, animated: false)
                }
                iv.frame = CGRect(origin: .zero, size: scroll.bounds.size)
                scroll.contentSize = scroll.bounds.size
                scroll.panGestureRecognizer.isEnabled = false
                scroll.bounces = false
                context.coordinator.lastOverlaySig = ""
            }
            if scroll.zoomScale <= 1.01 && iv.frame.size != scroll.bounds.size && scroll.bounds.width > 1 {
                iv.frame = CGRect(origin: .zero, size: scroll.bounds.size)
                scroll.contentSize = scroll.bounds.size
            }
            if let container = context.coordinator.overlayCtrl.containerView, container.frame != iv.bounds {
                container.frame = iv.bounds
            }
            if iv.bounds.width > 10 && iv.bounds.size != context.coordinator.lastReportedSize {
                context.coordinator.lastReportedSize = iv.bounds.size
                let sz = iv.bounds.size
                DispatchQueue.main.async { onImageBoundsReady?(sz) }
            }
        }

        let ctrl = context.coordinator.overlayCtrl
        ctrl.pageLabel = pageLabel
        ctrl.languageHint = languageHint
        let targetMode: ComicBubbleOverlayInteractionMode = ocrOverlays.isEmpty
            ? .none
            : (ocrOverlayEnabled ? .singleTap : .longPress)
        let sig = "\(ocrOverlays.count)-\(ocrOverlayEnabled)-\(pageLabel)-\(ocrOverlays.first?.rect.width ?? 0)"
        if sig != context.coordinator.lastOverlaySig || ctrl.interactionMode != targetMode {
            context.coordinator.lastOverlaySig = sig
            ctrl.interactionMode = targetMode
            ctrl.showHintOutlines = ocrOverlayEnabled
            ctrl.render(overlays: ocrOverlays)
        }
    }

    @MainActor
    final class Coordinator: NSObject, UIScrollViewDelegate, UIGestureRecognizerDelegate {
        var onZoneTap: (Int) -> Void
        var onImageBoundsReady: ((CGSize) -> Void)?
        var onLookupPayload: ((ComicBubbleLookupPayload) -> Void)?
        weak var scrollView: CenteringZoomScrollView?
        weak var imageView: UIImageView?
        weak var singleTapRecognizer: UITapGestureRecognizer?
        weak var doubleTapRecognizer: UITapGestureRecognizer?
        var doubleTapEnabled = true
        let overlayCtrl = ComicBubbleOverlayController()
        var lastReportedSize: CGSize = .zero
        var lastOverlaySig: String = ""

        init(
            onZoneTap: @escaping (Int) -> Void,
            onImageBoundsReady: ((CGSize) -> Void)?,
            onLookupPayload: ((ComicBubbleLookupPayload) -> Void)?
        ) {
            self.onZoneTap = onZoneTap
            self.onImageBoundsReady = onImageBoundsReady
            self.onLookupPayload = onLookupPayload
            super.init()
            overlayCtrl.onLookup = { [weak self] payload in
                self?.onLookupPayload?(payload)
            }
        }

        func gestureRecognizer(_ gestureRecognizer: UIGestureRecognizer, shouldRequireFailureOf otherGestureRecognizer: UIGestureRecognizer) -> Bool {
            gestureRecognizer === singleTapRecognizer && otherGestureRecognizer === doubleTapRecognizer && doubleTapEnabled
        }

        func viewForZooming(in scrollView: UIScrollView) -> UIView? { imageView }

        func scrollViewDidZoom(_ scrollView: UIScrollView) {
            let zoomed = scrollView.zoomScale > 1.01
            scrollView.panGestureRecognizer.isEnabled = zoomed
            scrollView.bounces = zoomed
            (scrollView as? CenteringZoomScrollView)?.centerZoomTarget()
        }

        @objc func handleSingleTap(_ gesture: UITapGestureRecognizer) {
            guard let scrollView else { return }
            if overlayCtrl.dismissActive() { return }
            if scrollView.zoomScale > 1.02 {
                onZoneTap(0)
                return
            }
            let pt = gesture.location(in: scrollView)
            let w = max(1.0, scrollView.bounds.width)
            let ratio = pt.x / w
            if ratio < 0.28 { onZoneTap(-1) }
            else if ratio > 0.72 { onZoneTap(1) }
            else { onZoneTap(0) }
        }

        @objc func handleDoubleTap(_ gesture: UITapGestureRecognizer) {
            guard let scrollView, let imageView else { return }
            let cur = scrollView.zoomScale
            if cur > 1.05 {
                scrollView.setZoomScale(1.0, animated: true)
            } else {
                let targetScale: CGFloat = 2.4
                let pt = gesture.location(in: imageView)
                let w = scrollView.bounds.width / targetScale
                let h = scrollView.bounds.height / targetScale
                scrollView.zoom(to: CGRect(x: pt.x - w / 2, y: pt.y - h / 2, width: w, height: h), animated: true)
            }
        }
    }
}

// MARK: - 统一条漫连页画布（整条缩放、留白切换、切后台防跳位、自动滚屏、长按识字）

struct WebtoonComicScrollView: UIViewRepresentable {
    let pageCount: Int
    @Binding var currentPage: Int
    var imageTick: Int
    var pageGap: Bool
    var autoScrollSpeed: CGFloat // pt/s, 0 = paused
    var languageHint: String = "ja"
    let imageAt: (Int) -> UIImage?
    let onRequestPage: (Int) -> Void
    let onToggleChrome: () -> Void
    var onOCRPageLookup: ((UIImage, CGPoint, CGSize, Int) -> Void)? = nil

    func makeCoordinator() -> Coordinator {
        Coordinator(currentPage: $currentPage, onRequestPage: onRequestPage, onToggleChrome: onToggleChrome, onOCRPageLookup: onOCRPageLookup)
    }

    func makeUIView(context: Context) -> UIScrollView {
        let scroll = UIScrollView()
        scroll.delegate = context.coordinator
        scroll.minimumZoomScale = 1.0
        scroll.maximumZoomScale = 4.0
        scroll.bouncesZoom = true
        scroll.showsHorizontalScrollIndicator = false
        scroll.showsVerticalScrollIndicator = false
        scroll.contentInsetAdjustmentBehavior = .never
        scroll.backgroundColor = .clear

        let stack = UIStackView()
        stack.axis = .vertical
        stack.alignment = .fill
        stack.spacing = pageGap ? 14 : 0
        stack.translatesAutoresizingMaskIntoConstraints = false
        scroll.addSubview(stack)

        NSLayoutConstraint.activate([
            stack.leadingAnchor.constraint(equalTo: scroll.contentLayoutGuide.leadingAnchor),
            stack.trailingAnchor.constraint(equalTo: scroll.contentLayoutGuide.trailingAnchor),
            stack.topAnchor.constraint(equalTo: scroll.contentLayoutGuide.topAnchor),
            stack.bottomAnchor.constraint(equalTo: scroll.contentLayoutGuide.bottomAnchor),
            stack.widthAnchor.constraint(equalTo: scroll.frameLayoutGuide.widthAnchor),
        ])

        let tap = UITapGestureRecognizer(target: context.coordinator, action: #selector(Coordinator.handleTap))
        scroll.addGestureRecognizer(tap)

        let lp = UILongPressGestureRecognizer(target: context.coordinator, action: #selector(Coordinator.handleLongPress(_:)))
        lp.minimumPressDuration = 0.35
        scroll.addGestureRecognizer(lp)

        context.coordinator.scrollView = scroll
        context.coordinator.stackView = stack
        return scroll
    }

    static func dismantleUIView(_ uiView: UIScrollView, coordinator: Coordinator) {
        coordinator.updateAutoScroll(speed: 0)
    }

    func updateUIView(_ scroll: UIScrollView, context: Context) {
        let coord = context.coordinator
        coord.onRequestPage = onRequestPage
        coord.onToggleChrome = onToggleChrome
        coord.onOCRPageLookup = onOCRPageLookup
        coord.stackView?.spacing = pageGap ? 14 : 0
        coord.rebuildSlotsIfNeeded(pageCount: pageCount, in: scroll)
        coord.refreshImages(imageAt: imageAt, width: scroll.bounds.width)
        coord.syncJumpIfNeeded(targetPage: currentPage)
        coord.updateAutoScroll(speed: autoScrollSpeed)
    }

    @MainActor
    final class Coordinator: NSObject, UIScrollViewDelegate {
        @Binding var currentPage: Int
        var onRequestPage: (Int) -> Void
        var onToggleChrome: () -> Void
        var onOCRPageLookup: ((UIImage, CGPoint, CGSize, Int) -> Void)?
        weak var scrollView: UIScrollView?
        weak var stackView: UIStackView?

        private var slotCount = 0
        private var imageViews: [UIImageView] = []
        private var heightConstraints: [NSLayoutConstraint] = []
        private var appliedImages: [Int: ObjectIdentifier] = [:]
        private var lastSyncedPage = -1
        private var isUpdatingScroll = false
        private var displayLink: CADisplayLink?
        private var autoSpeed: CGFloat = 0

        init(
            currentPage: Binding<Int>,
            onRequestPage: @escaping (Int) -> Void,
            onToggleChrome: @escaping () -> Void,
            onOCRPageLookup: ((UIImage, CGPoint, CGSize, Int) -> Void)?
        ) {
            self._currentPage = currentPage
            self.onRequestPage = onRequestPage
            self.onToggleChrome = onToggleChrome
            self.onOCRPageLookup = onOCRPageLookup
        }

        func viewForZooming(in scrollView: UIScrollView) -> UIView? { stackView }

        func rebuildSlotsIfNeeded(pageCount: Int, in scroll: UIScrollView) {
            guard pageCount != slotCount, let stack = stackView else { return }
            slotCount = pageCount
            appliedImages.removeAll()
            stack.arrangedSubviews.forEach { stack.removeArrangedSubview($0); $0.removeFromSuperview() }
            imageViews.removeAll()
            heightConstraints.removeAll()

            let defaultW = max(320, scroll.bounds.width > 10 ? scroll.bounds.width : UIScreen.main.bounds.width)
            let estH = round(defaultW / 0.72)
            for idx in 0..<pageCount {
                let iv = UIImageView()
                iv.contentMode = .scaleAspectFit
                iv.backgroundColor = UIColor.white.withAlphaComponent(0.03)
                iv.tag = idx
                iv.translatesAutoresizingMaskIntoConstraints = false
                let hc = iv.heightAnchor.constraint(equalToConstant: estH)
                hc.priority = .required
                hc.isActive = true
                stack.addArrangedSubview(iv)
                imageViews.append(iv)
                heightConstraints.append(hc)
            }
            lastSyncedPage = -1
        }

        func refreshImages(imageAt: (Int) -> UIImage?, width: CGFloat) {
            let w = width > 10 ? width : UIScreen.main.bounds.width
            let center = max(0, lastSyncedPage >= 0 ? lastSyncedPage : currentPage)
            let keepRange = max(0, center - 6)...min(max(0, imageViews.count - 1), center + 6)
            var aboveDelta: CGFloat = 0
            let scroll = scrollView
            for idx in 0..<imageViews.count {
                if !keepRange.contains(idx) {
                    if imageViews[idx].image != nil {
                        imageViews[idx].image = nil
                        appliedImages.removeValue(forKey: idx)
                    }
                    continue
                }
                guard let img = imageAt(idx) else { continue }
                let id = ObjectIdentifier(img)
                if appliedImages[idx] != id {
                    appliedImages[idx] = id
                    imageViews[idx].image = img
                    imageViews[idx].backgroundColor = .clear
                    let ratio = img.size.width > 0 ? img.size.height / img.size.width : (1 / 0.72)
                    let oldH = heightConstraints[idx].constant
                    let newH = max(120, round(w * ratio))
                    if abs(newH - oldH) > 0.5 {
                        if let scroll, idx < center {
                            let f = imageViews[idx].convert(imageViews[idx].bounds, to: scroll)
                            if f.maxY <= scroll.contentOffset.y + 4 {
                                aboveDelta += (newH - oldH)
                            }
                        }
                        heightConstraints[idx].constant = newH
                    }
                }
            }
            if abs(aboveDelta) > 0.5, let scroll {
                isUpdatingScroll = true
                scroll.layoutIfNeeded()
                let maxY = max(0, scroll.contentSize.height - scroll.bounds.height)
                let adjustedY = min(maxY, max(0, scroll.contentOffset.y + aboveDelta))
                scroll.setContentOffset(CGPoint(x: scroll.contentOffset.x, y: adjustedY), animated: false)
                isUpdatingScroll = false
            }
        }

        func syncJumpIfNeeded(targetPage: Int) {
            guard targetPage != lastSyncedPage, targetPage >= 0, targetPage < imageViews.count, let scroll = scrollView else { return }
            lastSyncedPage = targetPage
            DispatchQueue.main.async { [weak self, weak scroll] in
                guard let self, let scroll, targetPage == self.lastSyncedPage, targetPage < self.imageViews.count else { return }
                self.isUpdatingScroll = true
                scroll.layoutIfNeeded()
                let frame = self.imageViews[targetPage].convert(self.imageViews[targetPage].bounds, to: scroll)
                let maxY = max(0, scroll.contentSize.height - scroll.bounds.height)
                scroll.setContentOffset(CGPoint(x: scroll.contentOffset.x, y: min(maxY, max(0, frame.minY))), animated: false)
                self.isUpdatingScroll = false
                self.requestAround(targetPage)
            }
        }

        func scrollViewDidScroll(_ scrollView: UIScrollView) {
            guard !isUpdatingScroll else { return }
            let vis = visiblePageIndex()
            requestAround(vis)
            if vis != lastSyncedPage {
                lastSyncedPage = vis
                if currentPage != vis {
                    DispatchQueue.main.async {
                        if self.lastSyncedPage == vis { self.currentPage = vis }
                    }
                }
            }
        }

        private func visiblePageIndex() -> Int {
            guard let scroll = scrollView, !imageViews.isEmpty else { return 0 }
            let probeY = scroll.contentOffset.y + scroll.bounds.height * 0.35
            for (idx, iv) in imageViews.enumerated() {
                let f = iv.convert(iv.bounds, to: scroll)
                if f.maxY >= probeY { return idx }
            }
            return imageViews.count - 1
        }

        private func requestAround(_ center: Int) {
            guard (0..<slotCount).contains(center) else { return }
            for idx in max(0, center - 1)...min(slotCount - 1, center + 3) {
                onRequestPage(idx)
            }
        }

        func updateAutoScroll(speed: CGFloat) {
            autoSpeed = speed
            if speed > 0 {
                if displayLink == nil {
                    let dl = CADisplayLink(target: self, selector: #selector(tickAutoScroll(_:)))
                    dl.add(to: .main, forMode: .common)
                    displayLink = dl
                }
            } else {
                displayLink?.invalidate()
                displayLink = nil
            }
        }

        @objc private func tickAutoScroll(_ link: CADisplayLink) {
            guard autoSpeed > 0, let scroll = scrollView else { return }
            if scroll.isDragging || scroll.isTracking || scroll.isDecelerating { return }
            let dt = CGFloat(min(0.05, link.targetTimestamp - link.timestamp))
            let maxY = max(0, scroll.contentSize.height - scroll.bounds.height)
            if scroll.contentOffset.y >= maxY - 1 {
                updateAutoScroll(speed: 0)
                return
            }
            let nextY = min(maxY, scroll.contentOffset.y + autoSpeed * max(dt, 1 / 60))
            scroll.setContentOffset(CGPoint(x: scroll.contentOffset.x, y: nextY), animated: false)
        }

        @objc func handleTap() { onToggleChrome() }

        @objc func handleLongPress(_ gr: UILongPressGestureRecognizer) {
            guard gr.state == .began, let scroll = scrollView else { return }
            let ptInScroll = gr.location(in: scroll)
            for (idx, iv) in imageViews.enumerated() {
                let pt = scroll.convert(ptInScroll, to: iv)
                if iv.bounds.contains(pt), let img = iv.image {
                    onOCRPageLookup?(img, pt, iv.bounds.size, idx)
                    return
                }
            }
        }
    }
}

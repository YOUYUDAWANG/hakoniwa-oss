import ImageIO
import SwiftUI
import UIKit

/// 原生 120Hz UIScrollView 图片缩放容器（支持双指缩放、双击定点放大/还原、GIF 硬件帧动画）。
struct ZoomableImageScrollContainer: UIViewRepresentable {
    let image: UIImage
    var gifData: Data?
    @Binding var isZoomed: Bool
    var onSingleTap: () -> Void

    func makeCoordinator() -> Coordinator {
        Coordinator(parent: self)
    }

    func makeUIView(context: Context) -> UIScrollView {
        let scroll = CenteringZoomScrollView()
        scroll.delegate = context.coordinator
        scroll.minimumZoomScale = 1.0
        scroll.maximumZoomScale = 4.0
        scroll.bouncesZoom = true
        scroll.showsHorizontalScrollIndicator = false
        scroll.showsVerticalScrollIndicator = false
        scroll.backgroundColor = .clear
        scroll.contentInsetAdjustmentBehavior = .never

        let imageView = UIImageView()
        imageView.contentMode = .scaleAspectFit
        imageView.clipsToBounds = true
        imageView.isUserInteractionEnabled = true
        configureImage(on: imageView)
        scroll.zoomTargetView = imageView
        scroll.addSubview(imageView)
        context.coordinator.imageView = imageView
        context.coordinator.scrollView = scroll

        let doubleTap = UITapGestureRecognizer(target: context.coordinator, action: #selector(Coordinator.handleDoubleTap(_:)))
        doubleTap.numberOfTapsRequired = 2
        scroll.addGestureRecognizer(doubleTap)

        let singleTap = UITapGestureRecognizer(target: context.coordinator, action: #selector(Coordinator.handleSingleTap))
        singleTap.numberOfTapsRequired = 1
        singleTap.require(toFail: doubleTap)
        scroll.addGestureRecognizer(singleTap)

        return scroll
    }

    func updateUIView(_ scrollView: UIScrollView, context: Context) {
        context.coordinator.parent = self
        if let iv = context.coordinator.imageView, iv.image !== image && gifData == nil {
            iv.image = image
            (scrollView as? CenteringZoomScrollView)?.resetImageLayout()
        }
    }

    private func configureImage(on imageView: UIImageView) {
        if let gifData, let animated = Self.decodeAnimatedGIF(gifData) {
            imageView.animationImages = animated.frames
            imageView.animationDuration = animated.duration
            imageView.image = animated.frames.first ?? image
            imageView.startAnimating()
        } else {
            imageView.image = image
        }
    }

    private static func decodeAnimatedGIF(_ data: Data) -> (frames: [UIImage], duration: TimeInterval)? {
        guard let src = CGImageSourceCreateWithData(data as CFData, nil) else { return nil }
        let count = CGImageSourceGetCount(src)
        guard count > 1 else { return nil }
        var frames: [UIImage] = []
        var total: TimeInterval = 0
        for idx in 0..<min(count, 180) {
            guard let cg = CGImageSourceCreateImageAtIndex(src, idx, nil) else { continue }
            let props = CGImageSourceCopyPropertiesAtIndex(src, idx, nil) as? [CFString: Any]
            let gifDict = props?[kCGImagePropertyGIFDictionary] as? [CFString: Any]
            let delay = (gifDict?[kCGImagePropertyGIFUnclampedDelayTime] as? Double)
                ?? (gifDict?[kCGImagePropertyGIFDelayTime] as? Double) ?? 0.08
            total += max(0.02, delay)
            frames.append(UIImage(cgImage: cg))
        }
        guard !frames.isEmpty else { return nil }
        return (frames, total)
    }

    final class Coordinator: NSObject, UIScrollViewDelegate {
        var parent: ZoomableImageScrollContainer
        weak var imageView: UIImageView?
        weak var scrollView: CenteringZoomScrollView?

        init(parent: ZoomableImageScrollContainer) {
            self.parent = parent
        }

        func viewForZooming(in scrollView: UIScrollView) -> UIView? {
            imageView
        }

        func scrollViewDidZoom(_ scrollView: UIScrollView) {
            (scrollView as? CenteringZoomScrollView)?.centerContent()
            let zoomed = scrollView.zoomScale > 1.03
            if parent.isZoomed != zoomed {
                parent.isZoomed = zoomed
            }
        }

        @objc func handleSingleTap() {
            parent.onSingleTap()
        }

        @objc func handleDoubleTap(_ recognizer: UITapGestureRecognizer) {
            guard let scroll = scrollView, let iv = imageView else { return }
            if scroll.zoomScale > 1.05 {
                scroll.setZoomScale(1.0, animated: true)
            } else {
                let pt = recognizer.location(in: iv)
                let scale: CGFloat = 2.5
                let w = scroll.bounds.width / scale
                let h = scroll.bounds.height / scale
                let rect = CGRect(x: pt.x - w / 2, y: pt.y - h / 2, width: w, height: h)
                scroll.zoom(to: rect, animated: true)
            }
        }
    }
}

final class CenteringZoomScrollView: UIScrollView {
    weak var zoomTargetView: UIImageView?
    private var lastBoundsSize: CGSize = .zero

    override func layoutSubviews() {
        super.layoutSubviews()
        if bounds.size != lastBoundsSize && bounds.width > 0 && bounds.height > 0 {
            lastBoundsSize = bounds.size
            resetImageLayout()
        } else {
            centerContent()
        }
    }

    func resetImageLayout() {
        guard let iv = zoomTargetView, let img = iv.image, bounds.width > 0, bounds.height > 0 else { return }
        zoomScale = 1.0
        let imgW = max(1, img.size.width)
        let imgH = max(1, img.size.height)
        let ratio = min(bounds.width / imgW, bounds.height / imgH)
        let fitSize = CGSize(width: imgW * ratio, height: imgH * ratio)
        iv.frame = CGRect(origin: .zero, size: fitSize)
        contentSize = fitSize
        centerContent()
    }

    func centerContent() {
        guard let iv = zoomTargetView else { return }
        let offsetX = max(0, (bounds.width - contentSize.width) * 0.5)
        let offsetY = max(0, (bounds.height - contentSize.height) * 0.5)
        iv.center = CGPoint(x: contentSize.width * 0.5 + offsetX, y: contentSize.height * 0.5 + offsetY)
    }
}

import SwiftUI
import UIKit
import WebKit
import os

@MainActor
final class FoliateReaderController {
    weak var webView: WKWebView?
    weak var hostController: ReaderPageHostController?
    var onEvent: (ReaderEvent) -> Void = { _ in }

    @discardableResult
    func call(_ body: String, _ args: [String: Any] = [:]) async throws -> Any? {
        guard let webView else { return nil }
        return try await webView.callAsyncJavaScript(body, arguments: args, in: nil, contentWorld: .page)
    }

    func setInsets(top: CGFloat, bottom: CGFloat) {
        fire("window.reader?.setInsets?.({ top: t, bottom: b })", ["t": Double(top), "b": Double(bottom)])
    }

    func open(
        url: URL,
        cfi: String,
        chapterIndex: Int? = nil,
        fraction: Double = 0,
        prefs: BookPrefs,
        highlights: [BookHighlight],
        bookmarks: [BookBookmark],
        language: String = "",
        bookId: Int = 0
    ) async throws -> [String: Any] {
        var opts: [String: Any] = [
            "url": url.absoluteString, "cfi": cfi, "fraction": fraction, "prefs": prefs.jsonObject,
            "highlights": highlights.map(\.jsonObject),
            "marks": bookmarkOptions(bookmarks),
            "language": language,
            "bookId": bookId,
        ]
        if let chapterIndex { opts["chapterIndex"] = chapterIndex }
        return (try await call("return await window.reader.open(opts)", ["opts": opts]) as? [String: Any]) ?? [:]
    }

    static func describeError(_ error: Error) -> String {
        let ns = error as NSError
        if let msg = ns.userInfo["WKJavaScriptExceptionMessage"] as? String, !msg.isEmpty {
            log.error("reader JS exception: \(msg, privacy: .public)")
            return msg
        }
        return error.localizedDescription
    }

    /// 底层瞬时翻页（由原生 120Hz 翻页层包在视觉动画之下调用）。
    func stepPage(_ direction: String) async -> Bool {
        guard let res = try? await call("return await window.reader.stepPage(d)", ["d": direction]) as? [String: Any] else {
            return false
        }
        return (res["moved"] as? Bool) ?? false
    }

    func triggerEdgeTurn(left: Bool) {
        hostController?.triggerEdgeTapTurn(left: left)
    }

    func goTo(_ target: String, searchHit: Bool = false) {
        fire("return window.reader.goTo(t, hit)", ["t": target, "hit": searchHit])
    }
    func goToFraction(_ f: Double) { fire("return window.reader.goToFraction(f)", ["f": f]) }
    func back() { fire("window.reader.back()") }
    func search(_ query: String, requestID: Int) {
        fire("window.reader.search(query, id)", ["query": query, "id": requestID])
    }
    func clearSearch() { fire("window.reader.clearSearch()") }
    func setBookmarks(_ marks: [BookBookmark]) {
        fire("window.reader.setBookmarks(marks)", ["marks": bookmarkOptions(marks)])
    }

    private func bookmarkOptions(_ marks: [BookBookmark]) -> [[String: Any]] {
        marks.map { ["id": $0.id, "cfi": $0.cfi] }
    }
    func setPrefs(_ p: BookPrefs) { fire("return window.reader.setPrefs(p)", ["p": p.jsonObject]) }
    func setEnhancement(_ enh: BookChapterEnhancement) {
        guard let data = try? JSONEncoder().encode(enh),
              let obj = try? JSONSerialization.jsonObject(with: data) else { return }
        fire("window.reader.setEnhancement(e)", ["e": obj])
    }
    func stripFurigana(_ word: String) {
        fire("window.reader?.stripFurigana?.(w)", ["w": word])
    }
    func getChapterSentences() async -> [ReaderTTSSentence] {
        guard let raw = try? await call("return window.reader?.getChapterSentences?.() || []") as? [[String: Any]] else {
            return []
        }
        return raw.compactMap { item in
            guard let id = (item["id"] as? NSNumber)?.intValue,
                  let text = item["text"] as? String, !text.isEmpty else { return nil }
            let spoken = (item["spokenText"] as? String)?.trimmingCharacters(in: .whitespacesAndNewlines)
            return ReaderTTSSentence(
                id: id,
                pIdx: (item["pIdx"] as? NSNumber)?.intValue ?? 0,
                start: (item["start"] as? NSNumber)?.intValue ?? 0,
                end: (item["end"] as? NSNumber)?.intValue ?? 0,
                text: text,
                spokenText: (spoken?.isEmpty == false ? spoken! : text),
                isDialogue: (item["isDialogue"] as? Bool) ?? false,
                visible: (item["visible"] as? Bool) ?? false
            )
        }
    }
    func getVisibleSentenceIndex() async -> Int? {
        guard let idx = (try? await call("return window.reader?.getVisibleSentenceIndex?.() ?? -1") as? NSNumber)?.intValue,
              idx >= 0 else { return nil }
        return idx
    }
    func findSentenceForSelection(pIdx: Int?, quote: String) async -> Int? {
        var opts: [String: Any] = ["quote": quote]
        if let pIdx { opts["pIdx"] = pIdx }
        guard let idx = (try? await call("return window.reader?.findSentenceForSelection?.(o) ?? -1", ["o": opts]) as? NSNumber)?.intValue,
              idx >= 0 else { return nil }
        return idx
    }
    func getSentenceCfi(_ id: Int) async -> String {
        (try? await call("return window.reader?.getSentenceCfi?.(id) || ''", ["id": id]) as? String) ?? ""
    }
    func highlightTtsSentence(_ id: Int, autoTurn: Bool = true) {
        fire("return window.reader?.highlightTtsSentence?.(id, turn)", ["id": id, "turn": autoTurn])
    }
    func scrollToTtsSentence(_ id: Int) {
        fire("return window.reader?.scrollToTtsSentence?.(id)", ["id": id])
    }
    func advanceSpeech(_ id: Int, progress: Double) {
        fire("window.reader?.advanceSpeech?.(id, progress)", ["id": id, "progress": progress])
    }
    func clearTtsHighlight() {
        fire("window.reader?.clearTtsHighlight?.()")
    }
    func goToChapterIndex(_ idx: Int) async -> Bool {
        (try? await call("return await window.reader?.goToChapterIndex?.(i)", ["i": idx]) as? Bool) ?? false
    }
    func nextChapter() async -> Bool {
        (try? await call("return await window.reader?.nextChapter?.()") as? Bool) ?? false
    }
    func prevChapter() async -> Bool {
        (try? await call("return await window.reader?.prevChapter?.()") as? Bool) ?? false
    }
    func addHighlight(_ h: BookHighlight) { fire("return window.reader.addHighlight(h)", ["h": h.jsonObject]) }
    func removeHighlight(cfi: String) { fire("return window.reader.removeHighlight(c)", ["c": cfi]) }
    func deselect() { fire("window.reader.deselect()") }
    func close() { fire("window.reader.close()") }

    private func fire(_ body: String, _ args: [String: Any] = [:]) {
        Task { _ = try? await call(body, args) }
    }

    private static let log = Logger(subsystem: "org.hakoniwa.shuxi", category: "books-reader")

    fileprivate func receive(_ body: Any) {
        let type = ((body as? [String: Any])?["type"] as? String) ?? "?"
        Self.log.debug("bridge event \(type, privacy: .public)")
        guard let ev = ReaderEvent.parse(body) else { return }
        if case let .selectionState(active) = ev {
            hostController?.isSelecting = active
        } else if case .selectionCleared = ev {
            hostController?.isSelecting = false
        } else if case .selection = ev {
            hostController?.isSelecting = true
        } else if case .bridgeReady = ev {
            hostController?.pushFixedInsets()
        }
        onEvent(ev)
    }
}

/// 压掉重复的 iOS 原生黑选字菜单（保留系统长按放大镜与蓝色拖拽手柄），只留箱庭统一的一套浮条。
final class ReaderWKWebView: WKWebView {
    private static let suppressedSelectors: Set<String> = [
        "copy:", "cut:", "paste:", "selectAll:",
        "_lookup:", "_define:", "_translate:", "_share:", "_promptForReplace:", "_transliterateChinese:",
    ]

    override func canPerformAction(_ action: Selector, withSender sender: Any?) -> Bool {
        if Self.suppressedSelectors.contains(NSStringFromSelector(action)) {
            return false
        }
        return super.canPerformAction(action, withSender: sender)
    }

    override func buildMenu(with builder: any UIMenuBuilder) {
        super.buildMenu(with: builder)
        builder.remove(menu: .standardEdit)
        builder.remove(menu: .lookup)
        builder.remove(menu: .share)
        builder.remove(menu: .replace)
        builder.remove(menu: .format)
        builder.remove(menu: .textStyle)
        builder.remove(menu: .speech)
    }
}

/// 不让 WKUserContentController 强持有宿主（否则阅读器关了 WebView 也不释放）。
private final class WeakScriptHandler: NSObject, WKScriptMessageHandler {
    weak var target: ReaderPageHostController?
    init(_ target: ReaderPageHostController) { self.target = target }
    func userContentController(_ c: WKUserContentController, didReceive message: WKScriptMessage) {
        target?.didReceiveBridge(message.body)
    }
}

/// 3D 卷页容器里的单个书页槽位。
private final class ReaderPageSlotVC: UIViewController {
    let slotID = UUID()
    var snapshotView: UIView?
    var paperColor: UIColor = .clear {
        didSet { view.backgroundColor = paperColor }
    }

    override func viewDidLoad() {
        super.viewDidLoad()
        view.backgroundColor = paperColor
        view.clipsToBounds = true
    }

    func mountLiveWebView(_ webView: WKWebView) {
        if webView.superview !== view {
            webView.removeFromSuperview()
            webView.translatesAutoresizingMaskIntoConstraints = true
            webView.frame = view.bounds
            webView.autoresizingMask = [.flexibleWidth, .flexibleHeight]
            view.insertSubview(webView, at: 0)
        }
    }

    func installSnapshot(_ snap: UIView) {
        removeSnapshot()
        snap.frame = view.bounds
        snap.autoresizingMask = [.flexibleWidth, .flexibleHeight]
        view.addSubview(snap)
        snapshotView = snap
    }

    func removeSnapshot() {
        snapshotView?.removeFromSuperview()
        snapshotView = nil
    }
}

// MARK: - 120Hz 原生翻页容器（平推 Slide / 仿真 3D 卷页 Curl / 轻淡 Fade）

@MainActor
final class ReaderPageHostController: UIViewController, WKNavigationDelegate, UIGestureRecognizerDelegate, UIPageViewControllerDataSource, UIPageViewControllerDelegate {
    let controller: FoliateReaderController
    private(set) var webView: ReaderWKWebView!

    var paperColor: UIColor = BookPrefs.Theme.paper.paperUI
    var flow: BookPrefs.Flow = .paginated
    var pageTransition: BookPrefs.PageTransition = .slide
    var isRTL: Bool = false
    var reduceMotion: Bool = false
    var isSelecting: Bool = false

    // 锁死物理安全区（不随 statusBarHidden 塌陷，彻底消灭切工具栏时的正文跳动）
    private var lockedTopInset: CGFloat = 0
    private var lockedBottomInset: CGFloat = 0
    // 听书时给控制条留位。只在开启或停止听书时重排，轻点收放工具栏不翻页。
    var listeningInset: CGFloat = 0 {
        didSet {
            if oldValue != listeningInset, isViewLoaded { pushFixedInsets() }
        }
    }
    private var lastLayoutWidth: CGFloat = 0

    // Slide / Fade 状态（基于可打断 UIViewPropertyAnimator，支持连点丝滑接续与拖动意图形变阈值）
    private var panRecognizer: UIPanGestureRecognizer!
    private var isAnimatingTurn = false
    private var activeTurnAnimator: UIViewPropertyAnimator?
    private var activeTurnOverlay: (outgoing: UIView, dimmer: UIView)?
    private var dragOutgoing: UIView?
    private var dragDimmer: UIView?
    private var dragRight: Bool = false
    private var dragDirection: String = "next"
    private var dragStepStarted = false
    private var dragStepTask: Task<Bool, Never>?
    private var dragMoved: Bool?
    private let dragStepThreshold: CGFloat = 18

    // Curl（UIPageViewController .pageCurl）状态
    private var curlPageVC: UIPageViewController?
    private var curlActiveSlot: ReaderPageSlotVC?
    private var curlRTLApplied: Bool?
    private var curlOutgoingSlot: ReaderPageSlotVC?
    private var curlIncomingSlot: ReaderPageSlotVC?
    private var curlDirection: String = "next"
    private var curlStepTask: Task<Bool, Never>?

    init(controller: FoliateReaderController, background: UIColor) {
        self.controller = controller
        self.paperColor = background
        super.init(nibName: nil, bundle: nil)
    }

    @available(*, unavailable)
    required init?(coder: NSCoder) { fatalError("init(coder:) not supported") }

    override func viewDidLoad() {
        super.viewDidLoad()
        view.backgroundColor = paperColor
        view.clipsToBounds = true

        let config = WKWebViewConfiguration()
        config.setURLSchemeHandler(BookSchemeHandler(), forURLScheme: BookSchemeHandler.scheme)
        config.userContentController.add(WeakScriptHandler(self), name: "readerBridge")
        config.dataDetectorTypes = []
        config.allowsInlineMediaPlayback = true
        config.suppressesIncrementalRendering = false

        let web = ReaderWKWebView(frame: view.bounds, configuration: config)
        web.autoresizingMask = [.flexibleWidth, .flexibleHeight]
        web.isOpaque = false
        web.backgroundColor = paperColor
        web.scrollView.backgroundColor = paperColor
        web.scrollView.isScrollEnabled = false
        web.scrollView.bounces = false
        web.scrollView.contentInsetAdjustmentBehavior = .never
        web.allowsLinkPreview = false
        web.navigationDelegate = self
        #if DEBUG
        web.isInspectable = true
        #endif
        webView = web
        controller.webView = web
        controller.hostController = self

        panRecognizer = UIPanGestureRecognizer(target: self, action: #selector(handleSlidePan(_:)))
        panRecognizer.maximumNumberOfTouches = 1
        panRecognizer.delegate = self
        view.addGestureRecognizer(panRecognizer)

        mountDirectWebView()
        applyConfiguration(
            background: paperColor,
            flow: flow,
            transition: pageTransition,
            isRTL: isRTL,
            reduceMotion: reduceMotion
        )
        web.load(URLRequest(url: BookSchemeHandler.bridgeURL))
    }

    override func viewDidLayoutSubviews() {
        super.viewDidLayoutSubviews()
        let w = view.bounds.width
        if abs(w - lastLayoutWidth) > 2 {
            // 仅在横竖屏切换等真实尺寸变化时刷新锁定安全区
            lastLayoutWidth = w
            lockedTopInset = 0
            lockedBottomInset = 0
        }
        let winSafe = view.window?.safeAreaInsets ?? view.safeAreaInsets
        let topCand = max(winSafe.top, view.safeAreaInsets.top)
        let botCand = max(winSafe.bottom, view.safeAreaInsets.bottom)
        var changed = false
        if topCand > lockedTopInset { lockedTopInset = topCand; changed = true }
        if botCand > lockedBottomInset { lockedBottomInset = botCand; changed = true }
        if changed { pushFixedInsets() }
    }

    func pushFixedInsets() {
        let top = lockedTopInset > 0 ? lockedTopInset : 48
        let bot = lockedBottomInset > 0 ? lockedBottomInset : 24
        controller.setInsets(top: top, bottom: bot + listeningInset)
    }

    func applyConfiguration(
        background: UIColor,
        flow: BookPrefs.Flow,
        transition: BookPrefs.PageTransition,
        isRTL: Bool,
        reduceMotion: Bool
    ) {
        self.paperColor = background
        self.flow = flow
        self.pageTransition = transition
        self.isRTL = isRTL
        self.reduceMotion = reduceMotion

        view.backgroundColor = background
        webView?.backgroundColor = background
        webView?.scrollView.backgroundColor = background
        curlActiveSlot?.paperColor = background
        curlPageVC?.view.backgroundColor = background

        let wantCurl = (flow == .paginated && transition == .curl && !reduceMotion)
        if wantCurl {
            if curlPageVC == nil || curlRTLApplied != isRTL {
                teardownCurlController()
                setupCurlController()
            }
            panRecognizer.isEnabled = false
        } else {
            if curlPageVC != nil {
                teardownCurlController()
                mountDirectWebView()
            }
            panRecognizer.isEnabled = (flow == .paginated)
        }
    }

    private func mountDirectWebView() {
        guard let webView else { return }
        if webView.superview !== view {
            webView.removeFromSuperview()
            webView.frame = view.bounds
            webView.autoresizingMask = [.flexibleWidth, .flexibleHeight]
            view.insertSubview(webView, at: 0)
        }
        webView.transform = .identity
    }

    private func setupCurlController() {
        guard let webView else { return }
        let opts: [UIPageViewController.OptionsKey: Any] = [
            .spineLocation: UIPageViewController.SpineLocation.min.rawValue,
        ]
        let pvc = UIPageViewController(transitionStyle: .pageCurl, navigationOrientation: .horizontal, options: opts)
        pvc.dataSource = self
        pvc.delegate = self
        pvc.isDoubleSided = false
        pvc.view.backgroundColor = paperColor
        // 关键：RTL 日文竖排书强制从右往左语义，使书脊位于右侧、从左缘向右卷页，100% 贴合真实日文文库本物理！
        pvc.view.semanticContentAttribute = isRTL ? .forceRightToLeft : .forceLeftToRight

        // 禁用 UIPageViewController 内置点击翻页，保留我们精准的 28%/44%/28% 触区与 <ruby> 单击查词
        for gr in pvc.gestureRecognizers {
            if gr is UITapGestureRecognizer {
                gr.isEnabled = false
            } else if gr is UIPanGestureRecognizer {
                gr.delegate = self
            }
        }

        let initial = ReaderPageSlotVC()
        initial.paperColor = paperColor
        addChild(pvc)
        pvc.view.frame = view.bounds
        pvc.view.autoresizingMask = [.flexibleWidth, .flexibleHeight]
        view.addSubview(pvc.view)
        pvc.didMove(toParent: self)

        initial.loadViewIfNeeded()
        initial.view.frame = pvc.view.bounds
        initial.mountLiveWebView(webView)
        pvc.setViewControllers([initial], direction: .forward, animated: false)

        curlPageVC = pvc
        curlActiveSlot = initial
        curlRTLApplied = isRTL
    }

    private func teardownCurlController() {
        guard let pvc = curlPageVC else { return }
        curlOutgoingSlot?.removeSnapshot()
        curlIncomingSlot?.removeSnapshot()
        curlActiveSlot?.removeSnapshot()
        webView?.removeFromSuperview()
        pvc.willMove(toParent: nil)
        pvc.view.removeFromSuperview()
        pvc.removeFromParent()
        curlPageVC = nil
        curlActiveSlot = nil
        curlOutgoingSlot = nil
        curlIncomingSlot = nil
        curlRTLApplied = nil
    }

    func dismantle() {
        settleActiveSlideTurn()
        teardownCurlController()
        dragOutgoing?.removeFromSuperview()
        dragDimmer?.removeFromSuperview()
        webView?.configuration.userContentController.removeScriptMessageHandler(forName: "readerBridge")
        webView?.stopLoading()
    }

    // MARK: - 点击左右边触发原生 120Hz 可打断翻页

    private func settleActiveSlideTurn() {
        if let anim = activeTurnAnimator {
            anim.stopAnimation(true)
            activeTurnAnimator = nil
        }
        if let ov = activeTurnOverlay {
            ov.dimmer.removeFromSuperview()
            ov.outgoing.removeFromSuperview()
            activeTurnOverlay = nil
        }
        webView?.transform = .identity
        isAnimatingTurn = false
    }

    func triggerEdgeTapTurn(left: Bool) {
        guard flow == .paginated, !isSelecting else { return }
        if activeTurnAnimator != nil {
            // 连点立即收束当前未播完的过渡，绝不吞掉下一次翻页
            settleActiveSlideTurn()
        }
        guard !isAnimatingTurn else { return }
        let direction = (left == isRTL) ? "next" : "prev"
        let slideOutgoingRight = left // 点左侧（日文右开下一页 / 左开上一页）：旧页向右优雅滑出

        if pageTransition == .curl, !reduceMotion, let pvc = curlPageVC, let current = curlActiveSlot {
            performCurlTapTurn(pvc: pvc, current: current, direction: direction)
            return
        }
        performSlideOrFadeTapTurn(direction: direction, outgoingRight: slideOutgoingRight)
    }

    private func performSlideOrFadeTapTurn(direction: String, outgoingRight: Bool) {
        guard let webView, let outgoing = webView.snapshotView(afterScreenUpdates: false) else { return }
        isAnimatingTurn = true
        outgoing.frame = view.bounds

        let useSlide = (pageTransition == .slide && !reduceMotion)
        let dimmer = UIView(frame: view.bounds)
        dimmer.backgroundColor = UIColor.black.withAlphaComponent(useSlide ? 0.06 : 0.0)
        dimmer.isUserInteractionEnabled = false

        if useSlide {
            applyPaperShadow(to: outgoing, trailingLeft: outgoingRight)
        }
        view.addSubview(dimmer)
        view.addSubview(outgoing)
        activeTurnOverlay = (outgoing, dimmer)

        Task { [weak self] in
            guard let self else { return }
            let moved = await self.controller.stepPage(direction)
            guard moved else {
                self.settleActiveSlideTurn()
                return
            }
            if useSlide {
                let travel = self.view.bounds.width + 24
                let shift: CGFloat = outgoingRight ? travel : -travel
                self.webView.transform = CGAffineTransform(translationX: outgoingRight ? -22 : 22, y: 0)
                let timing = UISpringTimingParameters(dampingRatio: 0.94, initialVelocity: CGVector(dx: 0.35, dy: 0))
                let anim = UIViewPropertyAnimator(duration: 0.23, timingParameters: timing)
                anim.isUserInteractionEnabled = true
                anim.addAnimations {
                    outgoing.transform = CGAffineTransform(translationX: shift, y: 0)
                    self.webView.transform = .identity
                    dimmer.alpha = 0
                }
                anim.addCompletion { [weak self] _ in
                    guard let self else { return }
                    if self.activeTurnAnimator === anim {
                        self.activeTurnAnimator = nil
                        self.activeTurnOverlay = nil
                        dimmer.removeFromSuperview()
                        outgoing.removeFromSuperview()
                        self.webView.transform = .identity
                        self.isAnimatingTurn = false
                    }
                    self.controller.onEvent(.turned(moved: true))
                }
                self.activeTurnAnimator = anim
                anim.startAnimation()
            } else {
                let dur: TimeInterval = self.reduceMotion ? 0.01 : 0.13
                let anim = UIViewPropertyAnimator(duration: dur, curve: .easeOut) {
                    outgoing.alpha = 0
                }
                anim.isUserInteractionEnabled = true
                anim.addCompletion { [weak self] _ in
                    guard let self else { return }
                    if self.activeTurnAnimator === anim {
                        self.activeTurnAnimator = nil
                        self.activeTurnOverlay = nil
                        dimmer.removeFromSuperview()
                        outgoing.removeFromSuperview()
                        self.isAnimatingTurn = false
                    }
                    self.controller.onEvent(.turned(moved: true))
                }
                self.activeTurnAnimator = anim
                anim.startAnimation()
            }
        }
    }

    private func performCurlTapTurn(pvc: UIPageViewController, current: ReaderPageSlotVC, direction: String) {
        guard let webView, let snap = webView.snapshotView(afterScreenUpdates: false) else { return }
        isAnimatingTurn = true
        current.installSnapshot(snap)

        let nextSlot = ReaderPageSlotVC()
        nextSlot.paperColor = paperColor
        nextSlot.loadViewIfNeeded()
        nextSlot.view.frame = pvc.view.bounds
        nextSlot.mountLiveWebView(webView)

        Task { [weak self] in
            guard let self else { return }
            let moved = await self.controller.stepPage(direction)
            guard moved else {
                current.mountLiveWebView(webView)
                current.removeSnapshot()
                self.isAnimatingTurn = false
                return
            }
            let navDir: UIPageViewController.NavigationDirection = (direction == "next") ? .forward : .reverse
            pvc.setViewControllers([nextSlot], direction: navDir, animated: !self.reduceMotion) { _ in
                current.removeSnapshot()
                self.curlActiveSlot = nextSlot
                self.isAnimatingTurn = false
                self.controller.onEvent(.turned(moved: true))
            }
        }
    }

    // MARK: - 120Hz 1:1 跟手横向平推手势（Slide / Fade 模式）

    private func applyPaperShadow(to v: UIView, trailingLeft: Bool) {
        v.layer.masksToBounds = false
        v.layer.shadowColor = UIColor.black.cgColor
        v.layer.shadowOpacity = 0.14
        v.layer.shadowRadius = 20
        v.layer.shadowOffset = CGSize(width: trailingLeft ? -6 : 6, height: 0)
        v.layer.shadowPath = UIBezierPath(rect: v.bounds).cgPath
    }

    @objc private func handleSlidePan(_ gr: UIPanGestureRecognizer) {
        guard flow == .paginated, pageTransition != .curl, let webView else { return }
        let tx = gr.translation(in: view).x
        let vx = gr.velocity(in: view).x
        let w = max(1, view.bounds.width)

        switch gr.state {
        case .began:
            if activeTurnAnimator != nil { settleActiveSlideTurn() }
            guard !isAnimatingTurn, !isSelecting else { return }
            isAnimatingTurn = true
            dragRight = (tx != 0 ? tx > 0 : vx >= 0)
            dragDirection = (dragRight == isRTL) ? "next" : "prev"
            dragMoved = nil
            dragStepStarted = false
            dragStepTask = nil

            let useSlide = (pageTransition == .slide && !reduceMotion)
            if let snap = webView.snapshotView(afterScreenUpdates: false) {
                snap.frame = view.bounds
                if useSlide { applyPaperShadow(to: snap, trailingLeft: dragRight) }
                let dimmer = UIView(frame: view.bounds)
                dimmer.backgroundColor = UIColor.black.withAlphaComponent(useSlide ? 0.07 : 0.0)
                dimmer.isUserInteractionEnabled = false
                view.addSubview(dimmer)
                view.addSubview(snap)
                dragDimmer = dimmer
                dragOutgoing = snap
            }

        case .changed:
            guard let outgoing = dragOutgoing else { return }
            // 超过 18pt 真实翻页意图后再让底层切页，避免轻碰/小幅回弹触发跨章重排
            if !dragStepStarted && abs(tx) >= dragStepThreshold {
                dragStepStarted = true
                dragRight = tx > 0
                dragDirection = (dragRight == isRTL) ? "next" : "prev"
                if pageTransition == .slide && !reduceMotion {
                    applyPaperShadow(to: outgoing, trailingLeft: dragRight)
                }
                let dir = dragDirection
                dragStepTask = Task { [weak self] in
                    guard let self else { return false }
                    let moved = await self.controller.stepPage(dir)
                    self.dragMoved = moved
                    return moved
                }
            }
            if pageTransition == .slide && !reduceMotion {
                let effective: CGFloat
                if dragMoved == false {
                    effective = tx * 0.20
                } else {
                    effective = dragRight ? max(-24, tx) : min(24, tx)
                }
                outgoing.transform = CGAffineTransform(translationX: effective, y: 0)
                let progress = min(1, abs(effective) / w)
                let parallax = (dragRight ? -1 : 1) * (1 - progress) * 24
                webView.transform = dragMoved == false ? .identity : CGAffineTransform(translationX: parallax, y: 0)
                dragDimmer?.alpha = dragMoved == false ? 0 : (1 - progress)
            }

        case .ended, .cancelled, .failed:
            let committedGesture = (gr.state == .ended) && (
                (dragRight ? (tx > w * 0.16 || vx > 320) : (tx < -w * 0.16 || vx < -320))
            )
            let outgoing = dragOutgoing
            let dimmer = dragDimmer
            let existingTask = dragStepTask
            let dir = dragDirection
            let toRight = dragRight
            dragOutgoing = nil
            dragDimmer = nil
            dragStepTask = nil
            dragStepStarted = false

            Task { [weak self] in
                guard let self else { return }
                let moved: Bool
                if let existingTask {
                    moved = await existingTask.value
                } else if committedGesture {
                    moved = await self.controller.stepPage(dir)
                } else {
                    moved = false
                }
                let shouldCommit = committedGesture && moved

                if shouldCommit {
                    if self.pageTransition == .slide && !self.reduceMotion {
                        let targetX: CGFloat = toRight ? (w + 26) : -(w + 26)
                        let remain = max(1, abs(targetX - (outgoing?.transform.tx ?? 0)))
                        let initVel = min(12, abs(vx) / remain)
                        let timing = UISpringTimingParameters(dampingRatio: 0.95, initialVelocity: CGVector(dx: initVel, dy: 0))
                        let anim = UIViewPropertyAnimator(duration: 0.22, timingParameters: timing)
                        anim.isUserInteractionEnabled = true
                        if let outgoing, let dimmer { self.activeTurnOverlay = (outgoing, dimmer) }
                        anim.addAnimations {
                            outgoing?.transform = CGAffineTransform(translationX: targetX, y: 0)
                            self.webView.transform = .identity
                            dimmer?.alpha = 0
                        }
                        anim.addCompletion { [weak self] _ in
                            guard let self else { return }
                            if self.activeTurnAnimator === anim {
                                self.activeTurnAnimator = nil
                                self.activeTurnOverlay = nil
                                dimmer?.removeFromSuperview()
                                outgoing?.removeFromSuperview()
                                self.webView.transform = .identity
                                self.isAnimatingTurn = false
                            }
                            self.controller.onEvent(.turned(moved: true))
                        }
                        self.activeTurnAnimator = anim
                        anim.startAnimation()
                    } else {
                        let dur: TimeInterval = self.reduceMotion ? 0.01 : 0.13
                        let anim = UIViewPropertyAnimator(duration: dur, curve: .easeOut) {
                            outgoing?.alpha = 0
                        }
                        if let outgoing, let dimmer { self.activeTurnOverlay = (outgoing, dimmer) }
                        anim.addCompletion { [weak self] _ in
                            guard let self else { return }
                            if self.activeTurnAnimator === anim {
                                self.activeTurnAnimator = nil
                                self.activeTurnOverlay = nil
                                dimmer?.removeFromSuperview()
                                outgoing?.removeFromSuperview()
                                self.webView.transform = .identity
                                self.isAnimatingTurn = false
                            }
                            self.controller.onEvent(.turned(moved: true))
                        }
                        self.activeTurnAnimator = anim
                        anim.startAnimation()
                    }
                } else {
                    // 取消或到书头书尾：先丝滑回弹，再在快照遮挡下把底层复原
                    let reverseDir = (dir == "next") ? "prev" : "next"
                    UIView.animate(
                        withDuration: 0.20,
                        delay: 0,
                        usingSpringWithDamping: 0.92,
                        initialSpringVelocity: 0.2,
                        options: [.curveEaseOut]
                    ) {
                        outgoing?.transform = .identity
                        self.webView.transform = .identity
                        dimmer?.alpha = 0
                    } completion: { _ in
                        Task { [weak self] in
                            guard let self else { return }
                            if moved { _ = await self.controller.stepPage(reverseDir) }
                            dimmer?.removeFromSuperview()
                            outgoing?.removeFromSuperview()
                            self.isAnimatingTurn = false
                        }
                    }
                }
            }

        default:
            break
        }
    }

    // MARK: - UIPageViewControllerDataSource & Delegate（真实 3D 卷页）

    private func prepareCurlTarget(from current: UIViewController, direction: String) -> UIViewController? {
        guard !isSelecting, !isAnimatingTurn,
              let curSlot = current as? ReaderPageSlotVC,
              let webView,
              let snap = webView.snapshotView(afterScreenUpdates: false) else { return nil }
        isAnimatingTurn = true
        curSlot.installSnapshot(snap)

        let nextSlot = ReaderPageSlotVC()
        nextSlot.paperColor = paperColor
        nextSlot.loadViewIfNeeded()
        nextSlot.view.frame = view.bounds
        nextSlot.mountLiveWebView(webView)

        curlOutgoingSlot = curSlot
        curlIncomingSlot = nextSlot
        curlDirection = direction
        curlStepTask = Task { [weak self] in
            guard let self else { return false }
            return await self.controller.stepPage(direction)
        }
        return nextSlot
    }

    func pageViewController(_ pageViewController: UIPageViewController, viewControllerAfter viewController: UIViewController) -> UIViewController? {
        prepareCurlTarget(from: viewController, direction: "next")
    }

    func pageViewController(_ pageViewController: UIPageViewController, viewControllerBefore viewController: UIViewController) -> UIViewController? {
        prepareCurlTarget(from: viewController, direction: "prev")
    }

    func pageViewController(
        _ pageViewController: UIPageViewController,
        didFinishAnimating finished: Bool,
        previousViewControllers: [UIViewController],
        transitionCompleted completed: Bool
    ) {
        let outgoing = curlOutgoingSlot
        let incoming = curlIncomingSlot
        let dir = curlDirection
        let task = curlStepTask
        curlOutgoingSlot = nil
        curlIncomingSlot = nil
        curlStepTask = nil

        Task { [weak self] in
            guard let self, let webView = self.webView else { return }
            let moved = await (task?.value ?? false)
            if completed && moved, let incoming {
                outgoing?.removeSnapshot()
                self.curlActiveSlot = incoming
                self.isAnimatingTurn = false
                self.controller.onEvent(.turned(moved: true))
            } else {
                // 取消卷页或触及首尾页：恢复 WebView 到原槽位并把底层无感退回
                if let outgoing {
                    outgoing.mountLiveWebView(webView)
                    if completed && !moved {
                        pageViewController.setViewControllers([outgoing], direction: .forward, animated: false)
                    }
                    if moved {
                        let reverseDir = (dir == "next") ? "prev" : "next"
                        _ = await self.controller.stepPage(reverseDir)
                    }
                    outgoing.removeSnapshot()
                    self.curlActiveSlot = outgoing
                }
                self.isAnimatingTurn = false
            }
        }
    }

    // MARK: - UIGestureRecognizerDelegate

    func gestureRecognizerShouldBegin(_ gestureRecognizer: UIGestureRecognizer) -> Bool {
        let interruptible = (gestureRecognizer === panRecognizer && activeTurnAnimator != nil)
        guard flow == .paginated, !isSelecting, (!isAnimatingTurn || interruptible) else { return false }
        if let pan = gestureRecognizer as? UIPanGestureRecognizer {
            let v = pan.velocity(in: view)
            if pan === panRecognizer {
                return abs(v.x) > abs(v.y) * 1.15
            }
            // UIPageViewController 内置 3D 卷页手势：只允许明显横向拖拽
            return abs(v.x) > abs(v.y) * 0.95
        }
        return true
    }

    func gestureRecognizer(_ gestureRecognizer: UIGestureRecognizer, shouldRecognizeSimultaneouslyWith otherGestureRecognizer: UIGestureRecognizer) -> Bool {
        false
    }

    // MARK: - WKNavigationDelegate & Bridge

    func didReceiveBridge(_ body: Any) {
        controller.receive(body)
    }

    func webView(_ webView: WKWebView, decidePolicyFor action: WKNavigationAction) async -> WKNavigationActionPolicy {
        guard let url = action.request.url else { return .cancel }
        if url.scheme == BookSchemeHandler.scheme || url.scheme == "blob" || url.scheme == "about" || url.scheme == "data" {
            return .allow
        }
        if action.navigationType == .linkActivated, ["http", "https", "mailto"].contains(url.scheme ?? "") {
            await UIApplication.shared.open(url)
        }
        return .cancel
    }

    func webViewWebContentProcessDidTerminate(_ webView: WKWebView) {
        controller.receive(["type": "error", "message": "阅读器进程被系统回收了，请重新打开这本书"])
    }
}

// MARK: - SwiftUI 入口

struct FoliateReaderWebView: UIViewControllerRepresentable {
    let controller: FoliateReaderController
    var background: UIColor
    var flow: BookPrefs.Flow = .paginated
    var pageTransition: BookPrefs.PageTransition = .slide
    var isRTL: Bool = false
    var reduceMotion: Bool = false
    var listeningInset: CGFloat = 0

    func makeUIViewController(context: Context) -> ReaderPageHostController {
        let vc = ReaderPageHostController(controller: controller, background: background)
        vc.flow = flow
        vc.pageTransition = pageTransition
        vc.isRTL = isRTL
        vc.reduceMotion = reduceMotion
        vc.listeningInset = listeningInset
        return vc
    }

    func updateUIViewController(_ uiViewController: ReaderPageHostController, context: Context) {
        uiViewController.listeningInset = listeningInset
        uiViewController.applyConfiguration(
            background: background,
            flow: flow,
            transition: pageTransition,
            isRTL: isRTL,
            reduceMotion: reduceMotion
        )
    }

    static func dismantleUIViewController(_ uiViewController: ReaderPageHostController, coordinator: ()) {
        uiViewController.dismantle()
    }
}

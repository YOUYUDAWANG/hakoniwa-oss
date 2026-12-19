import AppKit
import SwiftUI
import WebKit

/// Weak bridge so `WKUserContentController` never strongly retains the `Coordinator` / `WKWebView` graph.
private final class WeakMacReaderMessageHandler: NSObject, WKScriptMessageHandler {
    weak var target: WKScriptMessageHandler?
    init(target: WKScriptMessageHandler) { self.target = target }
    func userContentController(_ userContentController: WKUserContentController, didReceive message: WKScriptMessage) {
        target?.userContentController(userContentController, didReceive: message)
    }
}

struct MacReaderWebView: NSViewRepresentable {
    let controller: MacFoliateReaderController
    let prefsProvider: @MainActor () -> BookPrefs
    var onEscape: @MainActor () -> Bool = { false }

    func makeCoordinator() -> Coordinator { Coordinator(controller: controller) }

    func makeNSView(context: Context) -> ReaderMacWKWebView {
        let configuration = WKWebViewConfiguration()
        configuration.setURLSchemeHandler(controller.schemeHandler, forURLScheme: BookSchemeHandler.scheme)
        configuration.userContentController.add(
            WeakMacReaderMessageHandler(target: context.coordinator),
            name: "readerBridge"
        )
        #if DEBUG
        configuration.preferences.setValue(true, forKey: "developerExtrasEnabled")
        #endif

        let webView = ReaderMacWKWebView(frame: .zero, configuration: configuration)
        webView.navigationDelegate = context.coordinator
        webView.allowsMagnification = false
        webView.setValue(false, forKey: "drawsBackground")
        webView.canTrackpadTurn = { [weak controller] in
            guard let controller else { return false }
            return prefsProvider().flow == .paginated && !controller.hasActiveSelection
        }
        webView.keyHandler = { [weak controller] event in
            guard let controller else { return false }
            if event.keyCode == 53 { // Escape
                return onEscape()
            }
            // 带 ⌘ 修饰键的交给系统菜单与 SwiftUI 快捷键
            if event.modifierFlags.contains(.command) { return false }
            switch event.keyCode {
            case 123: // left
                controller.turnKey(left: true, prefs: prefsProvider())
                return true
            case 124: // right
                controller.turnKey(left: false, prefs: prefsProvider())
                return true
            case 49: // space：空格永远是下一页，Shift+空格上一页，不随竖排方向反转
                controller.turnSpace(previous: event.modifierFlags.contains(.shift))
                return true
            case 116: // page up
                controller.turnSpace(previous: true)
                return true
            case 121: // page down
                controller.turnSpace(previous: false)
                return true
            default:
                return false
            }
        }
        webView.swipeHandler = { [weak controller] fingerDeltaX in
            guard let controller else { return }
            // turnAction: 手指向左滑 (fingerDeltaX < 0) 为 swipe-left，向右滑 (fingerDeltaX > 0) 为 swipe-right。
            let towardLeft = fingerDeltaX > 0
            controller.triggerEdge(left: towardLeft, prefs: prefsProvider())
        }
        webView.wheelTurnHandler = { [weak controller] next in
            guard let controller else { return }
            controller.turnSpace(previous: !next)
        }
        controller.webView = webView
        webView.load(URLRequest(url: BookSchemeHandler.bridgeURL))
        return webView
    }

    func updateNSView(_ nsView: ReaderMacWKWebView, context: Context) {}

    static func dismantleNSView(_ nsView: ReaderMacWKWebView, coordinator: Coordinator) {
        nsView.configuration.userContentController.removeScriptMessageHandler(forName: "readerBridge")
        nsView.navigationDelegate = nil
        nsView.keyHandler = nil
        nsView.swipeHandler = nil
        nsView.wheelTurnHandler = nil
        nsView.canTrackpadTurn = nil
        nsView.stopLoading()
        if coordinator.controller?.webView === nsView {
            coordinator.controller?.webView = nil
        }
    }

    final class Coordinator: NSObject, WKScriptMessageHandler, WKNavigationDelegate {
        weak var controller: MacFoliateReaderController?
        init(controller: MacFoliateReaderController) { self.controller = controller }

        func userContentController(_ userContentController: WKUserContentController, didReceive message: WKScriptMessage) {
            guard message.name == "readerBridge" else { return }
            controller?.receive(message.body)
        }

        func webView(
            _ webView: WKWebView,
            decidePolicyFor navigationAction: WKNavigationAction,
            decisionHandler: @escaping (WKNavigationActionPolicy) -> Void
        ) {
            guard let url = navigationAction.request.url else {
                decisionHandler(.cancel)
                return
            }
            let scheme = (url.scheme ?? "").lowercased()
            if scheme == BookSchemeHandler.scheme || scheme == "about" || scheme == "blob" || scheme == "data" {
                decisionHandler(.allow)
                return
            }
            if navigationAction.navigationType == .linkActivated,
               (scheme == "http" || scheme == "https") {
                NSWorkspace.shared.open(url)
            }
            decisionHandler(.cancel)
        }

        func webView(_ webView: WKWebView, didFail navigation: WKNavigation!, withError error: Error) {
            controller?.onEvent(.error(error.localizedDescription))
        }

        func webView(_ webView: WKWebView, didFailProvisionalNavigation navigation: WKNavigation!, withError error: Error) {
            controller?.onEvent(.error(error.localizedDescription))
        }

        func webViewWebContentProcessDidTerminate(_ webView: WKWebView) {
            controller?.onWebContentTerminated?()
        }
    }
}

final class ReaderMacWKWebView: WKWebView {
    var keyHandler: ((NSEvent) -> Bool)?
    var swipeHandler: ((CGFloat) -> Void)?
    var wheelTurnHandler: ((Bool) -> Void)?
    var canTrackpadTurn: (() -> Bool)?

    private var trackpadAccumX: CGFloat = 0
    private var trackpadFired = false
    private let trackpadTurnThreshold: CGFloat = 42
    private var lastWheelTurnAt: TimeInterval = 0

    override var acceptsFirstResponder: Bool { true }

    override func viewDidMoveToWindow() {
        super.viewDidMoveToWindow()
        if window != nil {
            window?.makeFirstResponder(self)
        }
    }

    override func keyDown(with event: NSEvent) {
        if keyHandler?(event) == true { return }
        super.keyDown(with: event)
    }

    override func swipe(with event: NSEvent) {
        guard canTrackpadTurn?() ?? true else {
            super.swipe(with: event)
            return
        }
        if abs(event.deltaX) > 0.2 {
            swipeHandler?(event.deltaX)
        } else {
            super.swipe(with: event)
        }
    }

    /// 触控板双指横向滑翻页 + 实体鼠标滚轮分页翻页（有选区或滚动模式放行原生行为）。
    override func scrollWheel(with event: NSEvent) {
        guard canTrackpadTurn?() == true else {
            super.scrollWheel(with: event)
            return
        }
        if !event.hasPreciseScrollingDeltas {
            let dy = event.scrollingDeltaY
            if abs(dy) >= 1 {
                let now = ProcessInfo.processInfo.systemUptime
                if now - lastWheelTurnAt > 0.22 {
                    lastWheelTurnAt = now
                    wheelTurnHandler?(dy < 0)
                }
                return
            }
            super.scrollWheel(with: event)
            return
        }
        if event.phase == .began {
            trackpadAccumX = 0
            trackpadFired = false
        }
        let dx = event.scrollingDeltaX
        let dy = event.scrollingDeltaY
        if abs(dx) > abs(dy) * 1.35 {
            if event.momentumPhase != [] { return }
            if !trackpadFired {
                // 统一成手指物理移动方向：向左滑 < 0，向右滑 > 0。
                let fingerDX = event.isDirectionInvertedFromDevice ? dx : -dx
                trackpadAccumX += fingerDX
                if abs(trackpadAccumX) >= trackpadTurnThreshold {
                    trackpadFired = true
                    swipeHandler?(trackpadAccumX)
                }
            }
            if event.phase == .ended || event.phase == .cancelled {
                trackpadAccumX = 0
                trackpadFired = false
            }
            return
        }
        if event.phase == .ended || event.phase == .cancelled {
            trackpadAccumX = 0
            trackpadFired = false
        }
        super.scrollWheel(with: event)
    }
}

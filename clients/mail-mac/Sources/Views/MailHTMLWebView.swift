import AppKit
import SwiftUI
import WebKit

/// 零抖动高速复用 HTML 邮件视图：
/// - 共享预热池，切换邮件 0 进程重建
/// - 绑定 messageID + 渲染代次，杜绝快速切信导致高度串台
/// - 原生支持智能暗黑对比度、单封原纸白、宽表格局部滚动与正文内查找（⌘F）
struct MailHTMLWebView: NSViewRepresentable {
    let messageID: String
    let rawHTML: String
    let allowRemoteImages: Bool
    let isDarkSurface: Bool
    let fontScale: Double
    let senderDomain: String
    let translationMap: [String: String]?
    let translationMode: MailTranslationMode
    var findQuery: String = ""
    var findStepToken: Int = 0
    var findStepDelta: Int = 0
    let api: MailAPIClient
    @Binding var contentHeight: CGFloat
    let onHeightMeasured: (String, CGFloat) -> Void
    let onExternalLink: (URL) -> Void
    var onFindResult: ((MailWebFindResult) -> Void)? = nil

    func makeCoordinator() -> Coordinator {
        Coordinator(self)
    }

    func makeNSView(context: Context) -> NonScrollingMailWKWebView {
        let webView = MailWebViewPool.shared.acquire(api: api)
        context.coordinator.bind(to: webView)
        context.coordinator.renderIfNeeded(in: webView)
        return webView
    }

    func updateNSView(_ webView: NonScrollingMailWKWebView, context: Context) {
        context.coordinator.parent = self
        context.coordinator.bind(to: webView)
        context.coordinator.renderIfNeeded(in: webView)
        context.coordinator.applyFindIfNeeded(in: webView)
    }

    static func dismantleNSView(_ nsView: NonScrollingMailWKWebView, coordinator: Coordinator) {
        MailWebViewPool.shared.release(nsView)
    }

    static func rewriteLocalImagePaths(_ html: String, baseURL: URL? = nil) -> String {
        var s = html
        if let origin = baseURL?.absoluteString.trimmingCharacters(in: CharacterSet(charactersIn: "/")), !origin.isEmpty {
            s = s.replacingOccurrences(of: "src=\"\(origin)/api/mailbox/", with: "src=\"hkmail-res://api/mailbox/")
            s = s.replacingOccurrences(of: "src='\(origin)/api/mailbox/", with: "src='hkmail-res://api/mailbox/")
            s = s.replacingOccurrences(of: "url(\(origin)/api/mailbox/", with: "url(hkmail-res://api/mailbox/")
            s = s.replacingOccurrences(of: "url('\(origin)/api/mailbox/", with: "url('hkmail-res://api/mailbox/")
            s = s.replacingOccurrences(of: "url(\"\(origin)/api/mailbox/", with: "url(\"hkmail-res://api/mailbox/")
        }
        s = s.replacingOccurrences(of: "src=\"/api/mailbox/", with: "src=\"hkmail-res://api/mailbox/")
        s = s.replacingOccurrences(of: "src='/api/mailbox/", with: "src='hkmail-res://api/mailbox/")
        s = s.replacingOccurrences(of: "url(/api/mailbox/", with: "url(hkmail-res://api/mailbox/")
        s = s.replacingOccurrences(of: "url('/api/mailbox/", with: "url('hkmail-res://api/mailbox/")
        s = s.replacingOccurrences(of: "url(\"/api/mailbox/", with: "url(\"hkmail-res://api/mailbox/")
        return s
    }

    @MainActor
    final class Coordinator {
        var parent: MailHTMLWebView
        private var lastMessageID: String = ""
        private var lastRawHTML: String = ""
        private var lastAllowRemote: Bool = false
        private var lastDark: Bool = false
        private var lastFontScale: Int = 0
        private var lastTrMode: MailTranslationMode = .original
        private var lastTrCount: Int = 0
        private var currentGeneration: Int = 0
        private var lastFindQuery: String = ""
        private var lastFindStepToken: Int = 0

        init(_ parent: MailHTMLWebView) {
            self.parent = parent
        }

        func bind(to webView: NonScrollingMailWKWebView) {
            webView.onHeightChanged = { [weak self] msgID, gen, h in
                guard let self else { return }
                // 严格校验 messageID 与渲染代次，杜绝快速切信导致高度串台
                guard msgID == self.parent.messageID, gen == self.currentGeneration else { return }
                self.parent.onHeightMeasured(msgID, h)
                if abs(self.parent.contentHeight - h) >= 3 {
                    var tx = Transaction()
                    tx.disablesAnimations = true
                    withTransaction(tx) {
                        self.parent.contentHeight = h
                    }
                }
            }
            webView.onLinkActivated = { [weak self] url in
                self?.parent.onExternalLink(url)
            }
        }

        func renderIfNeeded(in webView: NonScrollingMailWKWebView) {
            let scaledInt = Int((parent.fontScale * 100).rounded())
            let trCount = parent.translationMap?.count ?? 0
            let same = (
                lastMessageID == parent.messageID &&
                lastRawHTML == parent.rawHTML &&
                lastAllowRemote == parent.allowRemoteImages &&
                lastDark == parent.isDarkSurface &&
                lastFontScale == scaledInt &&
                lastTrMode == parent.translationMode &&
                lastTrCount == trCount
            )
            guard !same else { return }
            lastMessageID = parent.messageID
            lastRawHTML = parent.rawHTML
            lastAllowRemote = parent.allowRemoteImages
            lastDark = parent.isDarkSurface
            lastFontScale = scaledInt
            lastTrMode = parent.translationMode
            lastTrCount = trCount
            lastFindQuery = ""

            let rewritten = MailHTMLWebView.rewriteLocalImagePaths(parent.rawHTML, baseURL: parent.api.baseURL)
            let payload: [String: Any] = [
                "html": rewritten,
                "theme": parent.isDarkSurface ? "dark" : "paper",
                "fontPx": 14.0 * max(0.85, min(1.5, parent.fontScale)),
                "trMode": parent.translationMode.rawValue,
                "trMap": parent.translationMap ?? [:],
                "allowRemoteImages": parent.allowRemoteImages,
            ]
            currentGeneration = MailWebViewPool.shared.render(in: webView, messageID: parent.messageID, payload: payload)
        }

        func applyFindIfNeeded(in webView: NonScrollingMailWKWebView) {
            let q = parent.findQuery.trimmingCharacters(in: .whitespacesAndNewlines)
            let stepChanged = parent.findStepToken != lastFindStepToken
            if q == lastFindQuery && !stepChanged { return }
            lastFindQuery = q
            lastFindStepToken = parent.findStepToken
            if q.isEmpty {
                MailWebViewPool.shared.clearFind(in: webView)
                parent.onFindResult?(MailWebFindResult(current: 0, total: 0))
            } else {
                let delta = stepChanged ? parent.findStepDelta : 0
                MailWebViewPool.shared.find(in: webView, query: q, step: delta) { [weak self] res in
                    self?.parent.onFindResult?(res)
                }
            }
        }
    }
}

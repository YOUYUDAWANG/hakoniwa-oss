import SwiftUI
import UIKit
import WebKit

// MARK: - 按需兜底：全屏挂载原版完整 /t3-app/ 网页工作台（用于交互式终端 / 网页预览，自动注入 hk_session Cookie）

struct T3WorkbenchFullScreenView: View {
    @Environment(HakoniwaModel.self) private var life
    @Environment(\.hkPalette) private var palette
    @Environment(\.dismiss) private var dismiss

    let target: T3ThreadJumpTarget

    @State private var isLoading = true
    @State private var loadError: String?
    @State private var reloadTick = 0

    private var workbenchURL: URL? {
        guard let origin = life.client?.origin else { return nil }
        return T3WorkbenchURLBuilder.makeURL(
            origin: origin,
            environmentId: target.environmentId,
            threadId: target.threadId,
            isLight: palette.isLight
        )
    }

    var body: some View {
        ZStack(alignment: .topTrailing) {
            palette.canvas.ignoresSafeArea()

            if let url = workbenchURL, let server = life.client?.server {
                T3AuthenticatedWebView(
                    url: url,
                    serverURL: server,
                    sessionToken: life.client?.sessionToken,
                    isLight: palette.isLight,
                    reloadTick: reloadTick,
                    onFinish: {
                        isLoading = false
                        loadError = nil
                    },
                    onError: { msg in
                        isLoading = false
                        loadError = msg
                    }
                )
                .ignoresSafeArea(edges: .bottom)

                if isLoading {
                    VStack(spacing: 10) {
                        ProgressView().tint(palette.inkMuted)
                        Text("正在连接完整 T3 工作台…")
                            .hkFont(13.5, .medium)
                            .foregroundStyle(palette.inkMuted)
                    }
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
                    .background(palette.canvas.opacity(0.88))
                    .allowsHitTesting(false)
                }

                if let loadError, !loadError.isEmpty {
                    VStack(spacing: 14) {
                        Text("完整工作台加载受阻")
                            .hkFont(17, .bold)
                            .foregroundStyle(palette.inkPrimary)
                        Text(loadError)
                            .hkFont(14)
                            .foregroundStyle(palette.inkSecondary)
                            .multilineTextAlignment(.center)
                            .padding(.horizontal, 28)
                        HStack(spacing: 12) {
                            SpaceActionPill(label: "重试", style: .primary) {
                                isLoading = true
                                self.loadError = nil
                                reloadTick += 1
                            }
                            SpaceActionPill(label: "返回箱庭", style: .secondary) {
                                dismiss()
                            }
                        }
                    }
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
                    .background(palette.canvas)
                }
            } else {
                VStack(spacing: 12) {
                    Text("尚未配置箱庭服务器地址，无法打开完整工作台。")
                        .hkFont(14.5)
                        .foregroundStyle(palette.inkMuted)
                    SpaceActionPill(label: "关闭", style: .secondary) { dismiss() }
                }
                .frame(maxWidth: .infinity, maxHeight: .infinity)
            }

            // 右上角极简原生液态玻璃操控胶囊（避开左上角 T3 自带侧栏抽屉开关）
            HStack(spacing: 2) {
                Button {
                    HibiHaptics.light()
                    isLoading = true
                    loadError = nil
                    reloadTick += 1
                } label: {
                    Image(systemName: "arrow.clockwise")
                        .font(.system(size: 14, weight: .semibold))
                        .foregroundStyle(palette.inkPrimary)
                        .frame(width: 38, height: 36)
                        .contentShape(Rectangle())
                }
                .buttonStyle(HakoniwaPressStyle())
                .accessibilityLabel("刷新工作台")

                Rectangle()
                    .fill(palette.divider)
                    .frame(width: 0.75, height: 16)

                Button {
                    HibiHaptics.light()
                    dismiss()
                } label: {
                    Image(systemName: "xmark")
                        .font(.system(size: 14, weight: .bold))
                        .foregroundStyle(palette.inkPrimary)
                        .frame(width: 38, height: 36)
                        .contentShape(Rectangle())
                }
                .buttonStyle(HakoniwaPressStyle())
                .accessibilityLabel("收起完整工作台")
            }
            .padding(.horizontal, 4)
            .spaceFloatingCapsule(prominence: 0.78, interactive: true)
            .padding(.trailing, 10)
            .padding(.top, 6)
        }
        .preferredColorScheme(palette.preferredColorScheme)
    }
}

struct T3AuthenticatedWebView: UIViewRepresentable {
    let url: URL
    let serverURL: URL
    let sessionToken: String?
    let isLight: Bool
    let reloadTick: Int
    var onFinish: () -> Void
    var onError: (String) -> Void

    static func makeSessionCookie(serverURL: URL, token: String) -> HTTPCookie? {
        let trimmed = token.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty, let host = serverURL.host, !host.isEmpty else { return nil }
        var props: [HTTPCookiePropertyKey: Any] = [
            .domain: host,
            .path: "/",
            .name: "hk_session",
            .value: trimmed,
        ]
        if serverURL.scheme?.lowercased() == "https" {
            props[.secure] = "TRUE"
        }
        return HTTPCookie(properties: props)
    }

    func makeCoordinator() -> Coordinator {
        Coordinator(parent: self)
    }

    func makeUIView(context: Context) -> WKWebView {
        let config = WKWebViewConfiguration()
        config.websiteDataStore = .default()
        config.allowsInlineMediaPlayback = true

        let wk = WKWebView(frame: .zero, configuration: config)
        wk.isOpaque = false
        wk.backgroundColor = .clear
        wk.scrollView.backgroundColor = .clear
        wk.allowsBackForwardNavigationGestures = true
        wk.navigationDelegate = context.coordinator
        wk.uiDelegate = context.coordinator

        context.coordinator.loadAuthenticated(in: wk, url: url, serverURL: serverURL, token: sessionToken)
        return wk
    }

    func updateUIView(_ wk: WKWebView, context: Context) {
        context.coordinator.parent = self
        if context.coordinator.lastAppearanceLight != isLight {
            context.coordinator.lastAppearanceLight = isLight
            let mode = isLight ? "light" : "dark"
            wk.evaluateJavaScript("window.__hkSetAppearance && window.__hkSetAppearance('\(mode)');", completionHandler: nil)
        }
        if context.coordinator.lastReloadTick != reloadTick {
            context.coordinator.lastReloadTick = reloadTick
            context.coordinator.loadAuthenticated(in: wk, url: url, serverURL: serverURL, token: sessionToken)
        }
    }

    final class Coordinator: NSObject, WKNavigationDelegate, WKUIDelegate {
        var parent: T3AuthenticatedWebView
        var lastReloadTick: Int
        var lastAppearanceLight: Bool

        init(parent: T3AuthenticatedWebView) {
            self.parent = parent
            self.lastReloadTick = parent.reloadTick
            self.lastAppearanceLight = parent.isLight
        }

        func loadAuthenticated(in webView: WKWebView, url: URL, serverURL: URL, token: String?) {
            let loadBlock = {
                var req = URLRequest(url: url)
                req.timeoutInterval = 30
                webView.load(req)
            }
            if let token, let cookie = T3AuthenticatedWebView.makeSessionCookie(serverURL: serverURL, token: token) {
                webView.configuration.websiteDataStore.httpCookieStore.setCookie(cookie) {
                    DispatchQueue.main.async(execute: loadBlock)
                }
            } else {
                loadBlock()
            }
        }

        func webView(_ webView: WKWebView, decidePolicyFor navigationAction: WKNavigationAction, decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
            guard let navURL = navigationAction.request.url else {
                decisionHandler(.cancel)
                return
            }
            let scheme = (navURL.scheme ?? "").lowercased()
            if scheme == "about" || scheme == "blob" || scheme == "data" {
                decisionHandler(.allow)
                return
            }
            if navURL.host?.lowercased() == parent.serverURL.host?.lowercased() {
                decisionHandler(.allow)
            } else {
                if navigationAction.navigationType == .linkActivated {
                    UIApplication.shared.open(navURL)
                }
                decisionHandler(.cancel)
            }
        }

        func webView(_ webView: WKWebView, decidePolicyFor navigationResponse: WKNavigationResponse, decisionHandler: @escaping (WKNavigationResponsePolicy) -> Void) {
            if navigationResponse.isForMainFrame,
               let http = navigationResponse.response as? HTTPURLResponse,
               http.statusCode >= 400 {
                let msg: String
                if http.statusCode == 401 || http.statusCode == 403 {
                    msg = "需要本人通行密钥登录态（HTTP \(http.statusCode)），请回箱庭重新解锁后再试。"
                } else if http.statusCode == 502 || http.statusCode == 503 {
                    msg = "暂时连不上家里电脑上的 T3 工作台（HTTP \(http.statusCode)）。"
                } else {
                    msg = "工作台返回了 HTTP \(http.statusCode)。"
                }
                DispatchQueue.main.async {
                    self.parent.onError(msg)
                }
                decisionHandler(.cancel)
                return
            }
            decisionHandler(.allow)
        }

        func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
            let mode = parent.isLight ? "light" : "dark"
            webView.evaluateJavaScript("window.__hkSetAppearance && window.__hkSetAppearance('\(mode)');", completionHandler: nil)
            DispatchQueue.main.async {
                self.parent.onFinish()
            }
        }

        func webView(_ webView: WKWebView, didFailProvisionalNavigation navigation: WKNavigation!, withError error: Error) {
            let nsErr = error as NSError
            if nsErr.domain == NSURLErrorDomain && nsErr.code == NSURLErrorCancelled { return }
            DispatchQueue.main.async {
                self.parent.onError(error.localizedDescription)
            }
        }

        func webView(_ webView: WKWebView, didFail navigation: WKNavigation!, withError error: Error) {
            let nsErr = error as NSError
            if nsErr.domain == NSURLErrorDomain && nsErr.code == NSURLErrorCancelled { return }
            DispatchQueue.main.async {
                self.parent.onError(error.localizedDescription)
            }
        }
    }
}

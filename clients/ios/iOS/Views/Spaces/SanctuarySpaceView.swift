import SwiftUI
import WebKit

/// 虹夏自留地（作为「更多」二级页推入，随笔 + 满幅作品陈列）。
struct SanctuarySpaceView: View {
    @Environment(HakoniwaModel.self) private var life
    @Environment(\.hkPalette) private var palette

    var body: some View {
        Group {
            if !life.owner {
                VStack(spacing: 12) {
                    Spacer()
                    Text("解锁后查看自留地与手作小工具。").hkFont(15).foregroundStyle(palette.inkMuted)
                    SpaceActionPill(label: "解锁箱庭", style: .primary) {
                        Task { await life.loginWithPasskey() }
                    }
                    Spacer()
                }
            } else {
                ScrollView(showsIndicators: false) {
                    VStack(alignment: .leading, spacing: 20) {
                        if let err = life.spaceErrors[.sanctuary] {
                            SpaceStatusBanner(message: err) {
                                Task { await life.loadSpace(.sanctuary, force: true) }
                            }
                        }

                        // 1. 她在想什么（随笔流）
                        let thoughts = (life.companionPulse?.nijikaThoughts ?? []).filter { !$0.displayLine.isEmpty }
                        if !thoughts.isEmpty {
                            VStack(alignment: .leading, spacing: 10) {
                                SpaceSectionTitle(title: "她在想什么", count: thoughts.count)
                                ForEach(thoughts.prefix(3)) { t in
                                    Button {
                                        HibiHaptics.light()
                                        Task {
                                            await life.askAboutSpace(.sanctuary, object: t.id, label: "她的随笔", prefill: "刚才看到你写的「\(t.displayLine)」，聊聊这个吧")
                                        }
                                    } label: {
                                        VStack(alignment: .leading, spacing: 4) {
                                            Text(t.displayLine)
                                                .hkFont(14.5, .medium)
                                                .lineSpacing(3)
                                                .foregroundStyle(palette.inkPrimary)
                                                .multilineTextAlignment(.leading)
                                            Text("点一下接着聊 ›")
                                                .hkFont(12)
                                                .foregroundStyle(palette.inkMuted)
                                        }
                                        .frame(maxWidth: .infinity, alignment: .leading)
                                        .padding(14)
                                        .background(palette.surface, in: RoundedRectangle(cornerRadius: 16, style: .continuous))
                                    }
                                    .buttonStyle(.plain)
                                }
                            }
                        }

                        // 2. 16:9 质感作品陈列
                        VStack(alignment: .leading, spacing: 14) {
                            SpaceSectionTitle(title: "手作作品", count: life.sanctuaryCreations.count)
                            if life.spaceLoading.contains(.sanctuary) && life.sanctuaryCreations.isEmpty {
                                ProgressView().tint(palette.inkMuted).frame(maxWidth: .infinity, minHeight: 160)
                            } else if life.sanctuaryCreations.isEmpty {
                                Text("自留地里还没有作品。点右上角让虹夏为你做一个趁手小工具。")
                                    .hkFont(14.5)
                                    .foregroundStyle(palette.inkMuted)
                                    .padding(.top, 8)
                            } else {
                                ForEach(life.sanctuaryCreations) { item in
                                    creationCard(item)
                                }
                            }
                        }
                    }
                    .padding(.horizontal, 18)
                    .padding(.top, 8)
                    .padding(.bottom, 30)
                }
                .refreshable {
                    await life.loadSpace(.sanctuary, force: true)
                }
            }
        }
        .background(palette.canvas.ignoresSafeArea())
        .navigationTitle("自留地")
        .navigationBarTitleDisplayMode(.large)
        .toolbar {
            ToolbarItem(placement: .topBarTrailing) {
                Button {
                    HibiHaptics.light()
                    Task {
                        await life.askAboutSpace(.sanctuary, object: "sanctuary", label: "自留地", prefill: "帮我在自留地里做个小工具：")
                    }
                } label: {
                    Image(systemName: "sparkles")
                }
                .accessibilityLabel("让虹夏做一个小工具")
            }
        }
        .task {
            await life.loadSpace(.sanctuary)
        }
    }

    private func creationCard(_ item: SanctuaryCreation) -> some View {
        ZStack(alignment: .topTrailing) {
            Button {
                life.activeSanctuarySlug = item.slug
            } label: {
                VStack(alignment: .leading, spacing: 0) {
                    // 16:10 预览头图画布（带作品类别标志与质感渐层，直接点开运行）
                    ZStack(alignment: .bottomLeading) {
                        LinearGradient(
                            colors: cardGradient(for: item),
                            startPoint: .topLeading,
                            endPoint: .bottomTrailing
                        )
                        .aspectRatio(16.0 / 9.0, contentMode: .fit)
                        .overlay(alignment: .topLeading) {
                            HStack(spacing: 6) {
                                if !item.seen && !item.isSample {
                                    Circle().fill(palette.accent).frame(width: 7, height: 7)
                                }
                                Text(item.kindLabel)
                                    .hkFont(11.5, .semibold)
                                    .foregroundStyle(palette.inkPrimary)
                                    .padding(.horizontal, 9)
                                    .padding(.vertical, 4)
                                    .background(palette.canvas.opacity(0.75), in: Capsule())
                            }
                            .padding(12)
                        }

                        VStack(alignment: .leading, spacing: 4) {
                            Text(item.title)
                                .hkFont(18, .bold)
                                .kerning(-0.3)
                                .foregroundStyle(palette.inkPrimary)
                                .lineLimit(2)
                            if !item.nijikaWords.isEmpty {
                                Text(item.nijikaWords)
                                    .hkFont(13.5)
                                    .foregroundStyle(palette.inkSecondary)
                                    .lineLimit(2)
                            }
                        }
                        .padding(14)
                    }
                }
                .clipShape(RoundedRectangle(cornerRadius: 16, style: .continuous))
                .overlay(
                    RoundedRectangle(cornerRadius: 16, style: .continuous)
                        .strokeBorder(palette.divider, lineWidth: 0.8)
                )
            }
            .buttonStyle(HakoniwaPressStyle())

            Button {
                HibiHaptics.selection()
                Task { await life.toggleSanctuaryHeart(slug: item.slug) }
            } label: {
                Image(systemName: item.heart ? "heart.fill" : "heart")
                    .hkFont(15, .semibold)
                    .foregroundStyle(item.heart ? palette.coral : palette.inkPrimary)
                    .symbolEffect(.bounce, value: item.heart)
                    .frame(width: 34, height: 34)
                    .background(palette.canvas.opacity(0.78), in: Circle())
                    .padding(10)
                    .contentShape(Rectangle())
            }
            .buttonStyle(HakoniwaPressStyle())
            .accessibilityLabel(item.heart ? "取消喜欢" : "喜欢")
        }
    }

    private func cardGradient(for item: SanctuaryCreation) -> [Color] {
        let seed = abs(item.slug.hashValue) % 3
        if palette.isLight {
            switch seed {
            case 0: return [Color(red: 0.96, green: 0.92, blue: 0.86), Color(red: 0.99, green: 0.98, blue: 0.96)]
            case 1: return [Color(red: 0.90, green: 0.94, blue: 0.91), Color(red: 0.98, green: 0.98, blue: 0.96)]
            default: return [Color(red: 0.93, green: 0.91, blue: 0.95), Color(red: 0.98, green: 0.97, blue: 0.96)]
            }
        } else {
            switch seed {
            case 0: return [Color(red: 0.19, green: 0.16, blue: 0.13), Color(red: 0.13, green: 0.12, blue: 0.11)]
            case 1: return [Color(red: 0.13, green: 0.18, blue: 0.15), Color(red: 0.12, green: 0.12, blue: 0.11)]
            default: return [Color(red: 0.17, green: 0.15, blue: 0.18), Color(red: 0.12, green: 0.12, blue: 0.11)]
            }
        }
    }
}

/// 隔离安全的自留地作品运行容器：完整注入 creationTheme + 严格 CSP + WKScriptMessageHandler 协议桥接（kv.get / kv.set / context.read_safe / talk.tell_nijika）。
struct SanctuaryRunnerSheet: View {
    @Environment(HakoniwaModel.self) private var life
    @Environment(\.hkPalette) private var palette
    @Environment(\.dismiss) private var dismiss
    let slug: String

    @State private var detail: SanctuaryCreation?
    @State private var loading = true
    @State private var kitScope: ChatScopeContext?
    @State private var errorMessage: String?


    var body: some View {
        NavigationStack {
            Group {
                if loading {
                    ProgressView().tint(palette.inkMuted)
                        .frame(maxWidth: .infinity, maxHeight: .infinity)
                } else if let errorMessage {
                    VStack(spacing: 12) {
                        Text(errorMessage).hkFont(14.5).foregroundStyle(palette.coral)
                        SpaceActionPill(label: "重试", style: .secondary) {
                            Task { await loadDetail() }
                        }
                    }
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
                } else if let detail, detail.isDeskKit {
                    ScrollView {
                        MuseDeskKitView(creation: detail, onScopeChange: { kitScope = $0 }, onOpenChat: { dismiss() })
                    }
                } else if let detail, detail.codeHtml?.isEmpty == false {
                    SanctuaryCodeView(detail: detail, onScopeChange: { kitScope = $0 }, onTell: { prompt in
                        dismiss()
                        Task {
                            await life.askAboutSpace(.sanctuary, object: slug, label: "作品 · \(detail.title)", prefill: prompt)
                        }
                    })
                    .id(detail.version)
                    .ignoresSafeArea(edges: .bottom)
                } else {
                    Text("这件作品暂时没有可运行的内容。")
                        .hkFont(14.5)
                        .foregroundStyle(palette.inkMuted)
                        .frame(maxWidth: .infinity, maxHeight: .infinity)
                }
            }
            .background { MusePageBackdrop() }
            .navigationTitle(detail?.title ?? "自留地")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .topBarLeading) {
                    Menu {
                        Button("让虹夏改这件") {
                            let selected = kitScope
                            let title = detail?.title ?? slug
                            let object = selected?.object ?? (detail?.isDeskKit == false ? "slug:" + slug : slug)
                            dismiss()
                            Task {
                                await life.askAboutSpace(selected?.area == "desk" ? .today : .sanctuary,
                                    object: object, label: selected?.label ?? title,
                                    prefill: "帮我改一下「\(title)」：", kitSnapshot: selected?.kitSnapshot)
                            }
                        }
                        .disabled(detail == nil || (detail?.isDeskKit == true && kitScope == nil))
                        if (detail?.version ?? 1) > 1 {
                            Button("退回上一版") {
                                Task {
                                    do {
                                        let revised = try await life.revertSanctuary(slug: slug)
                                        kitScope = nil
                                        detail = revised
                                        errorMessage = nil
                                    } catch {
                                        errorMessage = "退回上一版失败：\(error.localizedDescription)"
                                    }
                                }
                            }
                        }
                    } label: {
                        Image(systemName: "ellipsis.circle")
                            .hkFont(16)
                            .foregroundStyle(palette.inkPrimary)
                    }
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button("关闭") { dismiss() }
                }
            }
        }
        .preferredColorScheme(palette.preferredColorScheme)
        .tint(palette.accent)
        .task {
            await loadDetail()
        }
    }

    private func loadDetail() async {
        loading = true
        do {
            detail = try await life.fetchSanctuaryDetail(slug: slug)
            errorMessage = nil
        } catch {
            errorMessage = error.localizedDescription
        }
        loading = false
    }
}

/// 同一个隔离容器供聊天正文和大窗使用。内嵌时只接收控件状态，不触发切页或发言。
struct SanctuaryCodeView: View {
    @Environment(HakoniwaModel.self) private var life
    @Environment(\.hkPalette) private var palette
    let detail: SanctuaryCreation
    var inline = false
    var onScopeChange: ((ChatScopeContext) -> Void)?
    var onTell: ((String) -> Void)?
    @State private var readerControls: [String: NSNumber] = [:]
    @State private var ready = false
    @State private var height: CGFloat = 156

    private func controls(_ raw: String, restoring: Bool = false) -> [String: NSNumber]? {
        guard detail.readerScript != nil, let obj = try? JSONSerialization.jsonObject(with: Data(raw.utf8)) as? [String: Any],
              obj["id"] as? Int == detail.id, obj["slug"] as? String == detail.slug,
              let version = obj["version"] as? Int, version > 0,
              restoring ? version <= detail.version : version == detail.version,
              let values = obj["controls"] as? [String: NSNumber], values.count <= 64,
              values.allSatisfy({ k, n in
                  k.range(of: #"^[A-Za-z][A-Za-z0-9_-]{0,39}$"#, options: .regularExpression) != nil &&
                  k != "constructor" && k != "prototype" && abs(n.doubleValue) <= 1e15
              }) else { return nil }
        return values
    }

    var body: some View {
        let slug = detail.slug
        SanctuarySandboxedWebView(
            slug: slug,
            html: (detail.codeHtml ?? "") + (detail.readerScript ?? ""),
            isDark: !palette.isLight,
            onReady: { ready = true },
            onHeight: inline ? { height = $0 } : nil,
            onKvGet: { key in
                guard !detail.preview else { return nil }
                guard !inline || key == "chat_controls" else { return nil }
                let raw = await life.sanctuaryKvGet(slug: slug, key: key)
                if key == "chat_controls", let raw, let doc = controls(raw, restoring: true) {
                    readerControls.merge(doc) { local, _ in local }
                }
                return raw
            },
            onKvSet: { key, val in
                guard !detail.preview else { return false }
                guard !inline || key == "chat_controls" else { return false }
                if key == "chat_controls" {
                    guard let patch = controls(val) else { return false }
                    readerControls.merge(patch) { _, changed in changed }
                    let snap: [String: Any] = ["id": detail.id, "slug": slug, "version": detail.version,
                                               "state": readerControls]
                    let scope = ChatScopeContext(area: "sanctuary", object: "slug:" + slug, label: detail.title,
                        kitSnapshot: try? JSONSerialization.data(withJSONObject: snap))
                    onScopeChange?(scope)
                    if inline { life.visibleKitScopes[slug] = scope }
                    life.pendingScope = scope
                }
                return await life.sanctuaryKvSet(slug: slug, key: key, value: val)
            },
            onTellNijika: { prompt in onTell?(prompt) }
        )
        .id(palette.isLight)
        .opacity(ready ? 1 : 0)
        .frame(height: inline ? height : nil)
        .frame(maxWidth: .infinity, maxHeight: inline ? nil : .infinity)
        .overlay { if !ready { ProgressView().tint(palette.inkMuted) } }
    }
}

struct SanctuarySandboxedWebView: UIViewRepresentable {
    let slug: String
    let html: String
    let isDark: Bool
    var onReady: (() -> Void)? = nil
    var onHeight: ((CGFloat) -> Void)? = nil
    let onKvGet: (String) async -> String?
    let onKvSet: (String, String) async -> Bool
    let onTellNijika: (String) -> Void

    func makeCoordinator() -> Coordinator { Coordinator(parent: self) }

    func makeUIView(context: Context) -> WKWebView {
        let cfg = WKWebViewConfiguration()
        cfg.websiteDataStore = .nonPersistent()
        cfg.allowsInlineMediaPlayback = true
        cfg.mediaTypesRequiringUserActionForPlayback = onHeight == nil ? [] : .all
        let ucc = WKUserContentController()
        ucc.add(context.coordinator, name: "hakoniwaBridge")
        // 在文档脚本运行前注入 window.parent.postMessage 桥，与网页版 sanctuary-view.js 协议 100% 兼容
        let bridgeJS = """
        (function(){
          var nativeSend = function(msg){
            try { window.webkit.messageHandlers.hakoniwaBridge.postMessage(msg); } catch(e) {}
          };
          var fakeParent = { postMessage: function(msg){ nativeSend(msg); } };
          try { Object.defineProperty(window, 'parent', { get: function(){ return fakeParent; } }); } catch(e) { window.parent = fakeParent; }
          window.__hkDispatchFromHost = function(payload){
            window.dispatchEvent(new MessageEvent('message', { data: payload, origin: 'null' }));
          };
        })();
        """
        ucc.addUserScript(WKUserScript(source: bridgeJS, injectionTime: .atDocumentStart, forMainFrameOnly: true))
        if onHeight != nil {
            let fit = """
            new ResizeObserver(() => window.webkit.messageHandlers.hakoniwaBridge.postMessage({
                type: 'frame.resize', height: Math.ceil(document.body.getBoundingClientRect().height)
            })).observe(document.body);
            """
            ucc.addUserScript(WKUserScript(source: fit, injectionTime: .atDocumentEnd, forMainFrameOnly: true))
        }
        cfg.userContentController = ucc

        let web = WKWebView(frame: .zero, configuration: cfg)
        web.isOpaque = false
        web.backgroundColor = .clear
        web.navigationDelegate = context.coordinator
        context.coordinator.webView = web
        web.loadHTMLString(Self.prepareDocument(html: html, isDark: isDark), baseURL: nil)
        return web
    }

    func updateUIView(_ uiView: WKWebView, context: Context) {}

    static func dismantleUIView(_ uiView: WKWebView, coordinator: Coordinator) {
        uiView.configuration.userContentController.removeScriptMessageHandler(forName: "hakoniwaBridge")
    }

    private static func prepareDocument(html: String, isDark: Bool) -> String {
        let csp = "<meta http-equiv=\"Content-Security-Policy\" content=\"default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; img-src data: blob:; media-src data: blob:; font-src data:; connect-src 'none';\">"
        let themeCSS: String
        if isDark {
            themeCSS = """
            <style data-hakoniwa-creation-theme>
            :root{color-scheme:dark;--hk-text:#fff8ee;--hk-muted:#d8d0c4;--hk-accent:#f5cd73;--hk-on-accent:#211f1b;--hk-surface:rgba(255,255,255,.08);--hk-field:rgba(255,255,255,.10);--hk-line:rgba(255,248,238,.18)}
            :where(*){box-sizing:border-box}
            :where(html,body){margin:0;background:transparent;color:var(--hk-text);font:15px/1.65 -apple-system,BlinkMacSystemFont,"PingFang SC",sans-serif;overflow-wrap:anywhere}
            :where(body){padding:16px}
            :where(input,select,textarea,button){font:inherit;color:var(--hk-text);background:var(--hk-field);border:1px solid var(--hk-line);border-radius:10px;min-height:42px;padding:8px 12px}
            :where(button.hk-primary){background:var(--hk-accent);color:var(--hk-on-accent);border-color:transparent;font-weight:600}
            </style>
            """
        } else {
            themeCSS = """
            <style data-hakoniwa-creation-theme>
            :root{color-scheme:light;--hk-text:#1c1b19;--hk-muted:#6f6a62;--hk-accent:#c97619;--hk-on-accent:#ffffff;--hk-surface:rgba(255,255,255,.88);--hk-field:#ffffff;--hk-line:rgba(28,27,25,.12)}
            :where(*){box-sizing:border-box}
            :where(html,body){margin:0;background:transparent;color:var(--hk-text);font:15px/1.65 -apple-system,BlinkMacSystemFont,"PingFang SC",sans-serif;overflow-wrap:anywhere}
            :where(body){padding:16px}
            :where(input,select,textarea,button){font:inherit;color:var(--hk-text);background:var(--hk-field);border:1px solid var(--hk-line);border-radius:10px;min-height:42px;padding:8px 12px}
            :where(button.hk-primary){background:var(--hk-accent);color:var(--hk-on-accent);border-color:transparent;font-weight:600}
            </style>
            """
        }
        let headInject = "<meta name=\"viewport\" content=\"width=device-width,initial-scale=1,maximum-scale=1\">\(csp)\(themeCSS)"
        let stripped = html.replacingOccurrences(
            of: #"^\s*<!doctype[^>]*>"#,
            with: "",
            options: [.regularExpression, .caseInsensitive]
        )
        return "<!doctype html><head><meta charset=\"utf-8\">\(headInject)</head><body>\(stripped)"
    }

    final class Coordinator: NSObject, WKNavigationDelegate, WKScriptMessageHandler {
        let parent: SanctuarySandboxedWebView
        weak var webView: WKWebView?

        init(parent: SanctuarySandboxedWebView) { self.parent = parent }

        func webView(_ webView: WKWebView, decidePolicyFor navigationAction: WKNavigationAction, decisionHandler: @escaping @MainActor (WKNavigationActionPolicy) -> Void) {
            // 仅允许 loadHTMLString 初始内联文档（about: / applewebdata: / 空 URL），严禁任何外跳或链接点击
            let scheme = navigationAction.request.url?.scheme?.lowercased()
            let allowedScheme = (scheme == nil || scheme == "about" || scheme == "applewebdata")
            if navigationAction.navigationType == .other && allowedScheme {
                decisionHandler(.allow)
            } else {
                decisionHandler(.cancel)
            }
        }

        func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
            parent.onReady?()
        }

        func webView(_ webView: WKWebView, didFail navigation: WKNavigation!, withError error: Error) {
            parent.onReady?()
        }

        func webView(_ webView: WKWebView, didFailProvisionalNavigation navigation: WKNavigation!, withError error: Error) {
            parent.onReady?()
        }

        func userContentController(_ userContentController: WKUserContentController, didReceive message: WKScriptMessage) {
            guard let dict = message.body as? [String: Any],
                  let type = dict["type"] as? String else { return }
            let reqId = dict["reqId"]

            switch type {
            case "frame.resize":
                if let n = dict["height"] as? Double, n.isFinite, n > 0 {
                    parent.onHeight?(min(520, max(80, ceil(n))))
                }
            case "kv.get":
                guard let key = dict["key"] as? String else { return }
                Task { @MainActor in
                    let val = await parent.onKvGet(key)
                    var resp: [String: Any] = ["type": "kv.get.result", "key": key, "ok": true, "value": val ?? NSNull()]
                    if let reqId { resp["reqId"] = reqId }
                    dispatchReply(resp)
                }
            case "kv.set":
                guard let key = dict["key"] as? String else { return }
                let val = (dict["value"] as? String) ?? String(describing: dict["value"] ?? "")
                Task { @MainActor in
                    let ok = await parent.onKvSet(key, val)
                    var resp: [String: Any] = ["type": "kv.set.result", "key": key, "ok": ok]
                    if let reqId { resp["reqId"] = reqId }
                    dispatchReply(resp)
                }
            case "context.read_safe":
                let hour = Calendar.current.component(.hour, from: Date())
                var resp: [String: Any] = [
                    "type": "context.read_safe.result",
                    "context": ["cartridge": parent.isDark ? "rain" : "sunlit", "hour": hour, "songTitle": ""],
                ]
                if let reqId { resp["reqId"] = reqId }
                dispatchReply(resp)
            case "talk.tell_nijika":
                if let text = dict["text"] as? String, !text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                    Task { @MainActor in
                        parent.onTellNijika(text.trimmingCharacters(in: .whitespacesAndNewlines))
                    }
                }
            default:
                break
            }
        }

        @MainActor
        private func dispatchReply(_ payload: [String: Any]) {
            guard let data = try? JSONSerialization.data(withJSONObject: payload),
                  let jsonStr = String(data: data, encoding: .utf8) else { return }
            webView?.evaluateJavaScript("window.__hkDispatchFromHost && window.__hkDispatchFromHost(\(jsonStr));", completionHandler: nil)
        }
    }
}

import AppKit
import Foundation
import WebKit

/// 透传滚轮给外层 SwiftUI ScrollView，彻底消除嵌套双滚动条（横向滚动由宽表格自身容器接管）
final class NonScrollingMailWKWebView: WKWebView {
    var shellReady = false
    var currentMessageID: String = ""
    var renderGeneration: Int = 0
    var pendingRenderPayload: [String: Any]?
    var onHeightChanged: ((String, Int, CGFloat) -> Void)?
    var onLinkActivated: ((URL) -> Void)?

    override func scrollWheel(with event: NSEvent) {
        // 允许纯水平手势在宽表格内横向滑动，垂直滚轮透传给外层 ScrollView
        if abs(event.scrollingDeltaX) > abs(event.scrollingDeltaY) && abs(event.scrollingDeltaX) > 1 {
            super.scrollWheel(with: event)
            return
        }
        nextResponder?.scrollWheel(with: event)
    }
}

struct MailWebFindResult: Equatable, Sendable {
    let current: Int
    let total: Int
}

/// 全局共享 WKWebView 预热复用池（绑定 messageID + 渲染代次杜绝高度串台 + 零外链 CSP + 智能暗黑对比度）
@MainActor
final class MailWebViewPool: NSObject, WKNavigationDelegate, WKScriptMessageHandler {
    static let shared = MailWebViewPool()

    private var available: [NonScrollingMailWKWebView] = []
    private var apiRef: MailAPIClient?
    private let maxPoolSize = 4

    private override init() {
        super.init()
    }

    /// 供单元测试与核查使用：严格封禁裸 `https:` 图片加载，所有图片仅经 `hkmail-res:` 隐私代理或 `data:` / `cid:`
    nonisolated static let contentSecurityPolicy =
        "default-src 'none'; img-src hkmail-res: data: cid:; style-src 'unsafe-inline'; font-src data: -apple-system; script-src 'unsafe-inline';"

    /// 供单元测试验证正文暖色排版与无硬白补丁契约
    nonisolated static var shellHTMLSourceForTesting: String { shellHTML }

    func warmUpIfNeeded(api: MailAPIClient) {
        self.apiRef = api
        guard Bundle.main.bundleURL.pathExtension == "app" else { return }
        if available.isEmpty {
            available.append(makeWebView(api: api))
        }
    }

    func acquire(api: MailAPIClient) -> NonScrollingMailWKWebView {
        self.apiRef = api
        if let reused = available.popLast() {
            return reused
        }
        return makeWebView(api: api)
    }

    func release(_ webView: NonScrollingMailWKWebView) {
        webView.onHeightChanged = nil
        webView.onLinkActivated = nil
        webView.pendingRenderPayload = nil
        webView.currentMessageID = ""
        webView.renderGeneration &+= 1
        webView.evaluateJavaScript("window.__hkClearMail && window.__hkClearMail();", completionHandler: nil)
        if available.count < maxPoolSize {
            available.append(webView)
        }
    }

    @discardableResult
    func render(in webView: NonScrollingMailWKWebView, messageID: String, payload: [String: Any]) -> Int {
        webView.renderGeneration &+= 1
        let gen = webView.renderGeneration
        webView.currentMessageID = messageID
        var enriched = payload
        enriched["messageId"] = messageID
        enriched["generation"] = gen
        if webView.shellReady {
            applyPayload(enriched, messageID: messageID, generation: gen, to: webView)
        } else {
            webView.pendingRenderPayload = enriched
        }
        return gen
    }

    func find(
        in webView: NonScrollingMailWKWebView,
        query: String,
        step: Int = 0,
        completion: @escaping @MainActor (MailWebFindResult) -> Void
    ) {
        guard webView.shellReady else {
            completion(MailWebFindResult(current: 0, total: 0))
            return
        }
        webView.callAsyncJavaScript(
            "return window.__hkFind ? window.__hkFind(q, step) : { current: 0, total: 0 };",
            arguments: ["q": query, "step": step],
            in: nil,
            in: .page
        ) { result in
            if case .success(let val) = result, let dict = val as? [String: Any] {
                let cur = (dict["current"] as? NSNumber)?.intValue ?? 0
                let tot = (dict["total"] as? NSNumber)?.intValue ?? 0
                Task { @MainActor in
                    completion(MailWebFindResult(current: cur, total: tot))
                }
            } else {
                Task { @MainActor in
                    completion(MailWebFindResult(current: 0, total: 0))
                }
            }
        }
    }

    func clearFind(in webView: NonScrollingMailWKWebView) {
        guard webView.shellReady else { return }
        webView.evaluateJavaScript("window.__hkClearFind && window.__hkClearFind();", completionHandler: nil)
    }

    private func applyPayload(_ payload: [String: Any], messageID: String, generation: Int, to webView: NonScrollingMailWKWebView) {
        webView.callAsyncJavaScript(
            "return window.__hkRenderMail ? window.__hkRenderMail(payload) : { messageId: payload.messageId, generation: payload.generation, height: 120 };",
            arguments: ["payload": payload],
            in: nil,
            in: .page
        ) { [weak webView] result in
            guard let webView else { return }
            guard webView.currentMessageID == messageID, webView.renderGeneration == generation else { return }
            if case .success(let val) = result {
                if let dict = val as? [String: Any],
                   let respMsg = dict["messageId"] as? String,
                   let respGen = (dict["generation"] as? NSNumber)?.intValue,
                   let num = dict["height"] as? NSNumber {
                    guard respMsg == webView.currentMessageID, respGen == webView.renderGeneration else { return }
                    let h = max(60, CGFloat(num.doubleValue))
                    webView.onHeightChanged?(respMsg, respGen, h)
                } else if let num = val as? NSNumber {
                    let h = max(60, CGFloat(num.doubleValue))
                    webView.onHeightChanged?(messageID, generation, h)
                }
            }
        }
    }

    private func makeWebView(api: MailAPIClient) -> NonScrollingMailWKWebView {
        let config = WKWebViewConfiguration()
        config.websiteDataStore = .nonPersistent()
        config.suppressesIncrementalRendering = false

        let handler = MailProxySchemeHandler(api: api)
        config.setURLSchemeHandler(handler, forURLScheme: "hkmail-res")

        let ucc = WKUserContentController()
        ucc.add(WeakScriptHandler(target: self), name: "mailHeight")
        ucc.add(WeakScriptHandler(target: self), name: "mailLink")
        config.userContentController = ucc

        let wv = NonScrollingMailWKWebView(frame: CGRect(x: 0, y: 0, width: 680, height: 320), configuration: config)
        wv.navigationDelegate = self
        wv.setValue(false, forKey: "drawsBackground")
        wv.loadHTMLString(Self.shellHTML, baseURL: URL(string: "hkmail-res://local/"))
        return wv
    }

    func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
        guard let mailWV = webView as? NonScrollingMailWKWebView else { return }
        mailWV.shellReady = true
        if let pending = mailWV.pendingRenderPayload {
            mailWV.pendingRenderPayload = nil
            let mid = (pending["messageId"] as? String) ?? mailWV.currentMessageID
            let gen = (pending["generation"] as? Int) ?? mailWV.renderGeneration
            applyPayload(pending, messageID: mid, generation: gen, to: mailWV)
        }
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
        if url.scheme == "hkmail-res" || url.absoluteString == "about:blank" {
            decisionHandler(.allow)
            return
        }
        if navigationAction.navigationType == .linkActivated,
           let mailWV = webView as? NonScrollingMailWKWebView {
            mailWV.onLinkActivated?(url)
        }
        decisionHandler(.cancel)
    }

    func userContentController(_ userContentController: WKUserContentController, didReceive message: WKScriptMessage) {
        guard let mailWV = message.webView as? NonScrollingMailWKWebView else { return }
        if message.name == "mailHeight" {
            if let dict = message.body as? [String: Any],
               let msgID = dict["messageId"] as? String,
               let gen = (dict["generation"] as? NSNumber)?.intValue,
               let num = dict["height"] as? NSNumber {
                guard msgID == mailWV.currentMessageID, gen == mailWV.renderGeneration else { return }
                let h = max(60, CGFloat(num.doubleValue))
                mailWV.onHeightChanged?(msgID, gen, h)
            }
        } else if message.name == "mailLink", let href = message.body as? String, let url = URL(string: href) {
            mailWV.onLinkActivated?(url)
        }
    }

    // MARK: - Rock-Steady Shell Engine

    nonisolated private static let shellHTML = """
    <!doctype html>
    <html>
    <head>
    <meta charset="utf-8">
    <meta http-equiv="Content-Security-Policy" content="\(contentSecurityPolicy)">
    <style>
    html, body {
      margin: 0; padding: 0; width: 100%; overflow: hidden; background: transparent;
      -webkit-font-smoothing: antialiased;
    }
    *, *::before, *::after { box-sizing: border-box; }
    .hk-viewport { width: 100%; overflow-x: hidden; overflow-y: visible; }
    .hk-viewport.is-scrollable { overflow-x: auto; }
    .hk-mail-doc {
      margin: 0; padding: 4px 0 24px 0; max-width: 100%;
      font-family: -apple-system, BlinkMacSystemFont, "PingFang SC", "Hiragino Sans", sans-serif;
      font-size: 14px; line-height: 1.68; word-break: break-word; overflow-wrap: anywhere;
    }
    .hk-mail-doc[data-mail-theme="paper"] { color: #1c1b19; background: transparent; padding: 4px 0 24px 0; border-radius: 0; }
    .hk-mail-doc[data-mail-theme="dark"] { color: #efece6; background: transparent; padding: 4px 0 24px 0; }
    :where(.hk-mail-doc[data-mail-theme="dark"] [data-hk-light-bg="1"]) { color: #1c1b19; }
    .hk-mail-doc a { color: #8c5a20; text-decoration: none; cursor: pointer; }
    .hk-mail-doc a:hover { text-decoration: underline; text-underline-offset: 2px; }
    .hk-mail-doc[data-mail-theme="dark"] a { color: #dfaa62; }
    :where(.hk-mail-doc[data-mail-theme="dark"] [data-hk-light-bg="1"]) a { color: #8c5a20; }
    .hk-mail-doc img { max-width: 100%; height: auto; }
    .hk-mail-doc table { border-collapse: collapse; }
    .hk-wide-scroll {
      display: block; max-width: 100%; overflow-x: auto; overflow-y: visible;
      -webkit-overflow-scrolling: touch; margin: 4px 0;
    }
    .hk-mail-doc pre, .hk-mail-doc code { white-space: pre-wrap; word-break: break-word; border-radius: 5px; padding: 2px 5px; background: rgba(140,132,120,0.12); }
    .hk-mail-doc pre { max-width: 100%; overflow-x: auto; padding: 8px 10px; }
    .hk-mail-doc blockquote { margin: 10px 0; padding: 2px 12px; border-left: 2px solid rgba(140,132,120,0.34); opacity: 0.86; }
    .hk-mail-doc[data-mail-theme="dark"] hr { border: 0; border-top: 1px solid rgba(243,240,234,0.14); }
    .hk-quote-toggle {
      display: inline-flex; align-items: center; padding: 3px 10px; margin: 6px 0;
      border-radius: 999px; border: 0.5px solid rgba(140,132,120,0.30); background: rgba(140,132,120,0.08);
      color: inherit; font-size: 11.5px; cursor: pointer; opacity: 0.78;
    }
    .hk-quote-toggle:hover { opacity: 1; }
    .hk-tr-line {
      display: block; margin-top: 4px; padding-left: 9px;
      border-left: 2px solid rgba(178,116,42,0.42); font-size: 0.94em; opacity: 0.94; color: #7a5424;
    }
    .hk-mail-doc[data-mail-theme="dark"] .hk-tr-line { color: #e2c79b; border-left-color: rgba(229,160,74,0.52); }
    :where(.hk-mail-doc[data-mail-theme="dark"] [data-hk-light-bg="1"]) .hk-tr-line { color: #7a5424; }
    mark.hk-find-hit { background: rgba(229, 160, 74, 0.34); color: inherit; border-radius: 2px; padding: 0 1px; }
    mark.hk-find-active { background: #d68b2c; color: #111110 !important; border-radius: 2px; padding: 0 1px; }
    </style>
    </head>
    <body>
    <div class="hk-viewport" id="vp">
      <div class="hk-mail-doc" id="doc" data-mail-theme="paper"></div>
    </div>
    <script>
    (function() {
      const doc = document.getElementById('doc');
      const vp = document.getElementById('vp');
      let lastAvailW = 0;
      let lastReportedH = 0;
      let imgTimer = 0;
      let activeMsgId = '';
      let activeGen = 0;
      let findHits = [];
      let findIndex = -1;

      const NAMED_COLORS = {
        black: [0,0,0], white: [255,255,255], ivory: [255,255,240], snow: [255,250,250],
        ghostwhite: [248,248,255], whitesmoke: [245,245,245], linen: [250,240,230],
        floralwhite: [255,250,240], beige: [245,245,220], navy: [0,0,128], darkblue: [0,0,139],
        midnightblue: [25,25,112], darkslategray: [47,79,79], darkslategrey: [47,79,79],
        dimgray: [105,105,105], dimgrey: [105,105,105], gray: [128,128,128], grey: [128,128,128],
        maroon: [128,0,0], darkred: [139,0,0], darkgreen: [0,100,0], indigo: [75,0,130],
        purple: [128,0,128], brown: [165,42,42], charcoal: [54,69,79]
      };

      function parseColor(raw) {
        const s = String(raw || '').trim().toLowerCase().replace(/!important$/i, '').trim();
        if (!s || s === 'transparent' || s === 'inherit' || s === 'initial' || s === 'currentcolor') return null;
        if (NAMED_COLORS[s]) {
          const [r, g, b] = NAMED_COLORS[s];
          return { r, g, b, a: 1 };
        }
        const hex = s.match(/^#([0-9a-f]{3}|[0-9a-f]{4}|[0-9a-f]{6}|[0-9a-f]{8})$/i);
        if (hex) {
          let h = hex[1];
          if (h.length === 3 || h.length === 4) h = h.split('').map(c => c + c).join('');
          const r = parseInt(h.slice(0,2), 16), g = parseInt(h.slice(2,4), 16), b = parseInt(h.slice(4,6), 16);
          const a = h.length === 8 ? parseInt(h.slice(6,8), 16) / 255 : 1;
          return { r, g, b, a };
        }
        const rgb = s.match(/^rgba?\\(\\s*(\\d{1,3})\\s*[,\\s]\\s*(\\d{1,3})\\s*[,\\s]\\s*(\\d{1,3})(?:\\s*[,\\/]\\s*([0-9.]+))?\\s*\\)$/);
        if (rgb) {
          const a = rgb[4] !== undefined ? Number(rgb[4]) : 1;
          return { r: Number(rgb[1]), g: Number(rgb[2]), b: Number(rgb[3]), a: Number.isFinite(a) ? a : 1 };
        }
        return null;
      }

      function luminance(c) {
        return 0.2126 * c.r + 0.7152 * c.g + 0.0722 * c.b;
      }

      function isLightColor(raw) {
        const c = parseColor(raw);
        if (!c || c.a < 0.45) return false;
        return luminance(c) >= 185;
      }

      function liftDarkForeground(c) {
        const maxC = Math.max(c.r, c.g, c.b);
        const minC = Math.min(c.r, c.g, c.b);
        const sat = maxC - minC;
        if (sat < 28) {
          return '#efece6';
        }
        // 保留色相但将深色提亮至暖黑暗房下高对比温润可读区间
        const nr = Math.min(248, Math.round(145 + (c.r / 255) * 105));
        const ng = Math.min(244, Math.round(140 + (c.g / 255) * 105));
        const nb = Math.min(238, Math.round(134 + (c.b / 255) * 105));
        return 'rgb(' + nr + ',' + ng + ',' + nb + ')';
      }

      function applyDarkModeContrast() {
        for (const node of doc.querySelectorAll('[bgcolor], [style*="background"]')) {
          if (isLightColor(node.style?.backgroundColor) || isLightColor(node.getAttribute('bgcolor'))) {
            node.setAttribute('data-hk-light-bg', '1');
          }
        }
        for (const node of doc.querySelectorAll('[style*="color"], font[color], [color]')) {
          if (node.closest('[data-hk-light-bg="1"]')) continue;
          const rawColor = node.style?.color || node.getAttribute('color') || '';
          const parsed = parseColor(rawColor);
          if (!parsed || parsed.a < 0.2) continue;
          if (luminance(parsed) < 128) {
            const lifted = liftDarkForeground(parsed);
            node.style.setProperty('color', lifted, 'important');
            if (node.hasAttribute('color')) node.removeAttribute('color');
          }
        }
        for (const node of doc.querySelectorAll('[style*="border"]')) {
          if (node.closest('[data-hk-light-bg="1"]')) continue;
          const bc = parseColor(node.style?.borderColor);
          if (bc && bc.a >= 0.4 && luminance(bc) < 75) {
            node.style.borderColor = 'rgba(243,240,234,0.16)';
          }
        }
      }

      function wrapWideBlocks(availW) {
        // 先解除超宽表格固定像素宽度对纯文字的挤压，真正需要横向空间的宽表格套局部水平滚动容器，绝不缩放文字成蚂蚁
        for (const tbl of [...doc.querySelectorAll('table')]) {
          if (tbl.closest('.hk-wide-scroll')) continue;
          const w = Math.ceil(tbl.scrollWidth || tbl.offsetWidth || 0);
          if (w > availW + 4) {
            const wrapper = document.createElement('div');
            wrapper.className = 'hk-wide-scroll';
            tbl.parentNode?.insertBefore(wrapper, tbl);
            wrapper.appendChild(tbl);
          }
        }
      }

      function measureAndReport(force, msgId, gen) {
        const useMsg = msgId !== undefined ? msgId : activeMsgId;
        const useGen = gen !== undefined ? gen : activeGen;
        if (useMsg !== activeMsgId || useGen !== activeGen) return lastReportedH || 120;

        const availW = Math.floor(vp.clientWidth || document.documentElement.clientWidth);
        if (!availW || availW < 100) return lastReportedH || 120;
        if (!force && Math.abs(availW - lastAvailW) < 2) return lastReportedH || 120;
        lastAvailW = availW;

        vp.classList.remove('is-scrollable');
        wrapWideBlocks(availW);

        const natW = Math.ceil(Math.max(doc.scrollWidth, doc.offsetWidth));
        if (natW > availW + 4) {
          vp.classList.add('is-scrollable');
        }
        const finalH = Math.ceil(doc.scrollHeight);
        const reported = Math.max(60, finalH + 6);
        if (force || Math.abs(reported - lastReportedH) >= 3) {
          lastReportedH = reported;
          window.webkit?.messageHandlers?.mailHeight?.postMessage({
            messageId: activeMsgId,
            generation: activeGen,
            height: reported
          });
        }
        return reported;
      }

      function scheduleImgReflow(capturedMsgId, capturedGen) {
        if (imgTimer) clearTimeout(imgTimer);
        imgTimer = setTimeout(() => {
          imgTimer = 0;
          if (capturedMsgId !== activeMsgId || capturedGen !== activeGen) return;
          measureAndReport(true, capturedMsgId, capturedGen);
        }, 90);
      }

      doc.addEventListener('click', (ev) => {
        const a = ev.target?.closest?.('a[href]');
        if (!a) return;
        const href = a.getAttribute('href') || '';
        if (/^https?:\\/\\//i.test(href) || /^mailto:/i.test(href)) {
          ev.preventDefault();
          window.webkit?.messageHandlers?.mailLink?.postMessage(href);
        }
      });

      if (typeof ResizeObserver === 'function') {
        new ResizeObserver(() => {
          const w = Math.floor(vp.clientWidth || document.documentElement.clientWidth);
          if (w >= 100 && Math.abs(w - lastAvailW) >= 2 && activeMsgId) {
            measureAndReport(false, activeMsgId, activeGen);
          }
        }).observe(vp);
      }

      window.__hkClearFind = function() {
        for (const m of doc.querySelectorAll('mark.hk-find-hit')) {
          const parent = m.parentNode;
          if (!parent) continue;
          parent.replaceChild(document.createTextNode(m.textContent || ''), m);
          parent.normalize();
        }
        findHits = [];
        findIndex = -1;
      };

      window.__hkFind = function(query, step) {
        const q = String(query || '').trim();
        if (!q) {
          window.__hkClearFind();
          return { current: 0, total: 0 };
        }
        const qLower = q.toLowerCase();
        if (step !== 0 && findHits.length > 0 && doc.dataset.hkFindQuery === qLower) {
          findHits[findIndex]?.classList.remove('hk-find-active');
          findIndex = (findIndex + step + findHits.length) % findHits.length;
          const active = findHits[findIndex];
          active.classList.add('hk-find-active');
          active.scrollIntoView({ behavior: 'smooth', block: 'center' });
          return { current: findIndex + 1, total: findHits.length };
        }
        window.__hkClearFind();
        doc.dataset.hkFindQuery = qLower;
        const skip = new Set(['SCRIPT', 'STYLE', 'MARK']);
        const walker = document.createTreeWalker(doc, NodeFilter.SHOW_TEXT);
        const textNodes = [];
        let n = walker.nextNode();
        while (n) {
          const p = n.parentElement;
          if (p && !skip.has(p.tagName) && !p.closest('[hidden]') && (n.nodeValue || '').toLowerCase().includes(qLower)) {
            textNodes.push(n);
          }
          n = walker.nextNode();
        }
        for (const tn of textNodes) {
          const txt = tn.nodeValue || '';
          const lower = txt.toLowerCase();
          const frag = document.createDocumentFragment();
          let pos = 0;
          while (true) {
            const idx = lower.indexOf(qLower, pos);
            if (idx === -1) break;
            if (idx > pos) frag.appendChild(document.createTextNode(txt.slice(pos, idx)));
            const mk = document.createElement('mark');
            mk.className = 'hk-find-hit';
            mk.textContent = txt.slice(idx, idx + q.length);
            frag.appendChild(mk);
            findHits.push(mk);
            pos = idx + q.length;
          }
          if (pos < txt.length) frag.appendChild(document.createTextNode(txt.slice(pos)));
          tn.parentNode?.replaceChild(frag, tn);
        }
        if (findHits.length > 0) {
          findIndex = 0;
          findHits[0].classList.add('hk-find-active');
          findHits[0].scrollIntoView({ behavior: 'smooth', block: 'center' });
          return { current: 1, total: findHits.length };
        }
        return { current: 0, total: 0 };
      };

      window.__hkClearMail = function() {
        if (imgTimer) { clearTimeout(imgTimer); imgTimer = 0; }
        window.__hkClearFind();
        activeMsgId = '';
        activeGen += 1;
        doc.replaceChildren();
        lastReportedH = 0;
      };

      window.__hkRenderMail = function(payload) {
        if (imgTimer) { clearTimeout(imgTimer); imgTimer = 0; }
        window.__hkClearFind();
        lastReportedH = 0;
        activeMsgId = String(payload.messageId || '');
        activeGen = Number(payload.generation || 0);
        const capturedMsgId = activeMsgId;
        const capturedGen = activeGen;

        const html = String(payload.html || '');
        const theme = payload.theme === 'dark' ? 'dark' : 'paper';
        const fontPx = Number(payload.fontPx) || 14;
        const trMode = String(payload.trMode || 'original');
        const trMap = payload.trMap || {};
        const allowRemote = Boolean(payload.allowRemoteImages);

        doc.setAttribute('data-mail-theme', theme);
        doc.style.fontSize = fontPx + 'px';

        const tpl = document.createElement('template');
        tpl.innerHTML = html;
        const frag = tpl.content;

        for (const bad of frag.querySelectorAll('script,iframe,object,embed,form,input,textarea,button,select,svg,math,link,meta,base')) {
          bad.remove();
        }
        for (const el of frag.querySelectorAll('*')) {
          for (const attr of [...el.attributes]) {
            const k = attr.name.toLowerCase();
            const v = String(attr.value || '').trim();
            if (k.startsWith('on') || k === 'srcdoc') {
              el.removeAttribute(attr.name);
            } else if ((k === 'href' || k === 'src') && /^\\s*(?:javascript|vbscript|data:text\\/html|data:image\\/svg)/i.test(v)) {
              el.removeAttribute(attr.name);
            } else if (!allowRemote && (k === 'src' || k === 'srcset' || k === 'background') && /^\\s*https?:/i.test(v)) {
              el.removeAttribute(attr.name);
            } else if (k === 'style' && /url\\(\\s*['"]?https?:/i.test(v)) {
              // 严禁 CSS background-image 直连外部 URL 泄露本机 IP（即使已开图也仅允许 hkmail-res: 代理）
              const stripped = v.replace(/url\\(\\s*['"]?https?:[^)]*\\)/gi, 'none');
              el.setAttribute('style', stripped);
            }
          }
        }

        doc.replaceChildren(frag);

        if (theme === 'dark') {
          applyDarkModeContrast();
        } else {
          for (const node of doc.querySelectorAll('[bgcolor], [style*="background"]')) {
            if (isLightColor(node.style?.backgroundColor) || isLightColor(node.getAttribute('bgcolor'))) {
              node.setAttribute('data-hk-light-bg', '1');
            }
          }
        }

        const totalLen = (doc.textContent || '').trim().length;
        const quotes = [...doc.querySelectorAll('blockquote')].filter(bq => {
          if (bq.parentElement?.closest('blockquote')) return false;
          const len = (bq.textContent || '').trim().length;
          if (len < 80) return false;
          const cls = ((bq.className || '') + ' ' + (bq.parentElement?.className || '')).toLowerCase();
          const marked = bq.getAttribute('type') === 'cite' || /\\b(?:gmail_quote|yahoo_quoted|protonmail_quote|quote|quoted)\\b/.test(cls);
          return marked || (totalLen > 0 && len / totalLen <= 0.65 && len >= 120);
        });
        for (const bq of quotes) {
          const wrap = document.createElement('div');
          const btn = document.createElement('button');
          btn.type = 'button';
          btn.className = 'hk-quote-toggle';
          btn.textContent = '··· 展开引用原文';
          bq.hidden = true;
          btn.addEventListener('click', () => {
            bq.hidden = !bq.hidden;
            btn.textContent = bq.hidden ? '··· 展开引用原文' : '收起引用原文';
            measureAndReport(true, capturedMsgId, capturedGen);
          });
          bq.parentNode?.insertBefore(wrap, bq);
          wrap.append(btn, bq);
        }

        if (trMode !== 'original' && Object.keys(trMap).length > 0) {
          const skip = new Set(['SCRIPT','STYLE','PRE','CODE','TEXTAREA']);
          const walker = document.createTreeWalker(doc, NodeFilter.SHOW_TEXT);
          const targets = [];
          let cur = walker.nextNode();
          while (cur) {
            const p = cur.parentElement;
            if (p && !skip.has(p.tagName) && !p.closest('.hk-tr-line')) {
              const norm = (cur.nodeValue || '').replace(/\\s+/g, ' ').trim();
              if (norm && trMap[norm] && trMap[norm] !== norm) targets.push({ node: cur, dst: trMap[norm] });
            }
            cur = walker.nextNode();
          }
          for (const { node, dst } of targets) {
            if (trMode === 'translated') node.nodeValue = dst;
            else if (trMode === 'bilingual') {
              const span = document.createElement('span');
              span.className = 'hk-tr-line';
              span.textContent = ' ' + dst;
              node.parentNode?.insertBefore(span, node.nextSibling);
            }
          }
        }

        for (const img of doc.querySelectorAll('img')) {
          if (!img.complete) {
            img.addEventListener('load', () => scheduleImgReflow(capturedMsgId, capturedGen), { once: true });
            img.addEventListener('error', () => scheduleImgReflow(capturedMsgId, capturedGen), { once: true });
          }
        }

        const measuredH = measureAndReport(true, capturedMsgId, capturedGen);
        return { messageId: capturedMsgId, generation: capturedGen, height: measuredH };
      };
    })();
    </script>
    </body>
    </html>
    """
}

private final class WeakScriptHandler: NSObject, WKScriptMessageHandler {
    weak var target: WKScriptMessageHandler?
    init(target: WKScriptMessageHandler) { self.target = target }
    func userContentController(_ userContentController: WKUserContentController, didReceive message: WKScriptMessage) {
        target?.userContentController(userContentController, didReceive: message)
    }
}

private final class MailProxySchemeHandler: NSObject, WKURLSchemeHandler {
    private let api: MailAPIClient
    private var activeTasks: [ObjectIdentifier: Task<Void, Never>] = [:]
    private let lock = NSLock()

    init(api: MailAPIClient) {
        self.api = api
    }

    func webView(_ webView: WKWebView, start urlSchemeTask: WKURLSchemeTask) {
        guard let url = urlSchemeTask.request.url else {
            urlSchemeTask.didFailWithError(MailClientError(status: 400, message: "无效资源地址"))
            return
        }
        var relative = (url.host == "api") ? ("/api" + url.path) : url.path
        if let q = url.query, !q.isEmpty { relative += "?\(q)" }

        let key = ObjectIdentifier(urlSchemeTask)
        let task = Task { [weak self] in
            guard let self else { return }
            defer { self.lock.withLock { _ = self.activeTasks.removeValue(forKey: key) } }
            do {
                let (data, mime) = try await self.api.fetchSameOriginResource(relativePathAndQuery: relative)
                if Task.isCancelled { return }
                let resp = URLResponse(url: url, mimeType: mime, expectedContentLength: data.count, textEncodingName: nil)
                urlSchemeTask.didReceive(resp)
                urlSchemeTask.didReceive(data)
                urlSchemeTask.didFinish()
            } catch {
                if Task.isCancelled { return }
                urlSchemeTask.didFailWithError(error)
            }
        }
        lock.withLock { activeTasks[key] = task }
    }

    func webView(_ webView: WKWebView, stop urlSchemeTask: WKURLSchemeTask) {
        let key = ObjectIdentifier(urlSchemeTask)
        let task = lock.withLock { activeTasks.removeValue(forKey: key) }
        task?.cancel()
    }
}

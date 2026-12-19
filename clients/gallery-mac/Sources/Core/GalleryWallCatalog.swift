import Foundation
import JavaScriptCore

/// 独立「看图」壁纸目录加载结果（对应箱庭前端单一真源 `os-skin.js` + `wallpaper-data.js`）。
struct GalleryWallCatalogResult {
    let themes: [(id: String, label: String)]
    let walls: [[String: Any]]
    let source: Source

    enum Source: String, Equatable, Sendable {
        case remote
        case bundled
    }
}

/// 零 WebKit 壁纸目录加载器：
/// - 优先从箱庭服务端拉取 `/static/views/os-skin.js` 与 `/static/space/wallpaper-data.js`（跟随线上更新）；
/// - 离线或远端不可达时，自动回退到打包自仓库同一真源的静态 JS；
/// - 使用系统自带 `JavaScriptCore`（`JSContext`）求值，沿用 `WALL_THEMES`、`themeOfWallpaper` 与 `shortWallName` 规则，绝不手工复制壁纸清单。
final class GalleryWallCatalogLoader: @unchecked Sendable {
    private let baseURLProvider: () -> URL
    private let urlSession: URLSession
    private let bundle: Bundle
    private let fallbackFilesProvider: (() -> (skinURL: URL, dataURL: URL)?)?
    private let lock = NSLock()
    private var cached: GalleryWallCatalogResult?

    init(
        baseURLProvider: @escaping () -> URL = { GalleryAPI.shared.effectiveBaseURL },
        urlSession: URLSession? = nil,
        bundle: Bundle = .main,
        fallbackFilesProvider: (() -> (skinURL: URL, dataURL: URL)?)? = nil
    ) {
        self.baseURLProvider = baseURLProvider
        if let urlSession {
            self.urlSession = urlSession
        } else {
            let cfg = URLSessionConfiguration.ephemeral
            cfg.timeoutIntervalForRequest = 8
            cfg.timeoutIntervalForResource = 12
            self.urlSession = URLSession(configuration: cfg)
        }
        self.bundle = bundle
        self.fallbackFilesProvider = fallbackFilesProvider
    }

    func invalidateCache() {
        lock.withLock { cached = nil }
    }

    func load(forceRefresh: Bool = false) async -> GalleryWallCatalogResult? {
        if !forceRefresh, let hit = lock.withLock({ cached }) {
            return hit
        }
        if let remote = await loadRemote() {
            lock.withLock { cached = remote }
            return remote
        }
        if let bundled = loadBundled() {
            lock.withLock { cached = bundled }
            return bundled
        }
        return nil
    }

    private func loadRemote() async -> GalleryWallCatalogResult? {
        let base = baseURLProvider()
        guard let skinURL = URL(string: "/static/views/os-skin.js", relativeTo: base)?.absoluteURL,
              let dataURL = URL(string: "/static/space/wallpaper-data.js", relativeTo: base)?.absoluteURL else {
            return nil
        }
        async let skinText = fetchText(from: skinURL)
        async let dataText = fetchText(from: dataURL)
        guard let skinJS = await skinText, let dataJS = await dataText else { return nil }
        guard let parsed = try? Self.evaluate(skinJS: skinJS, wallpaperDataJS: dataJS) else { return nil }
        return GalleryWallCatalogResult(themes: parsed.themes, walls: parsed.walls, source: .remote)
    }

    func loadBundled() -> GalleryWallCatalogResult? {
        let urls: (skinURL: URL, dataURL: URL)?
        if let custom = fallbackFilesProvider?() {
            urls = custom
        } else if let s = bundle.url(forResource: "os-skin", withExtension: "js", subdirectory: "WallCatalog")
            ?? bundle.url(forResource: "os-skin", withExtension: "js"),
            let d = bundle.url(forResource: "wallpaper-data", withExtension: "js", subdirectory: "WallCatalog")
            ?? bundle.url(forResource: "wallpaper-data", withExtension: "js") {
            urls = (s, d)
        } else {
            urls = nil
        }
        guard let (skinURL, dataURL) = urls,
              let skinJS = try? String(contentsOf: skinURL, encoding: .utf8),
              let dataJS = try? String(contentsOf: dataURL, encoding: .utf8),
              let parsed = try? Self.evaluate(skinJS: skinJS, wallpaperDataJS: dataJS) else {
            return nil
        }
        return GalleryWallCatalogResult(themes: parsed.themes, walls: parsed.walls, source: .bundled)
    }

    private func fetchText(from url: URL) async -> String? {
        var req = URLRequest(url: url)
        req.cachePolicy = .reloadIgnoringLocalCacheData
        req.setValue("HakoniwaGallery/1.0 (Macintosh; macOS)", forHTTPHeaderField: "User-Agent")
        guard let (data, resp) = try? await urlSession.data(for: req),
              let http = resp as? HTTPURLResponse,
              (200..<300).contains(http.statusCode),
              let text = String(data: data, encoding: .utf8),
              !text.isEmpty else {
            return nil
        }
        return text
    }

    /// 用系统自带 `JavaScriptCore` 对箱庭单一真源 JS 求值（零 WebKit、零 DOM）。
    static func evaluate(skinJS: String, wallpaperDataJS: String) throws -> (themes: [(id: String, label: String)], walls: [[String: Any]]) {
        let cleanedSkin = stripModuleSyntax(skinJS)
        let cleanedData = stripModuleSyntax(wallpaperDataJS)

        // 与 hakoniwa/static/space/gallery-mine.js 的 shortWallName 及 ShellWindowController.swift 保持同一口径
        let script = """
        (function() {
          \(cleanedSkin)
          \(cleanedData)
          const shortWallName = (w) => String((w && w.name) || '')
            .replace(/^(?:二十四節気|一日の光|四季の記憶|薄明かりの少女|記憶の風景|夕末×Rella实景|いる風景)\\s+/, '')
            .replace(/^(?:へちま|xilmo@夕末|夕末|Rella|mignon)(?:风|×实景)?\\s*·\\s*/, '')
            .replace(/^[^\\[]*\\[([^\\]]+)\\].*$/, '$1')
            .replace(/\\s*·\\s*\\[.*$/, '')
            .slice(0, 24);
          const themes = (typeof WALL_THEMES !== 'undefined' && Array.isArray(WALL_THEMES) ? WALL_THEMES : [])
            .map((t) => ({ id: String(t.id), label: String(t.label) }));
          const themeLabels = {};
          for (const t of themes) { themeLabels[t.id] = t.label; }
          const rawList = (typeof getAllWallpapers === 'function' ? getAllWallpapers() : []);
          const walls = rawList.filter((w) => w && w.src).map((w) => {
            const tid = (typeof themeOfWallpaper === 'function') ? String(themeOfWallpaper(w)) : 'scenery';
            return {
              id: String(w.id || ''),
              src: String(w.src || ''),
              name: shortWallName(w),
              full_name: String(w.name || ''),
              theme_id: tid,
              theme_label: themeLabels[tid] || '壁纸',
              cast: String(w.cast || ''),
              loc: String(w.loc || ''),
              tag: String(w.tag || ''),
              note: String(w.note || ''),
              portrait: Boolean(w.orient === 'portrait' || w.mcat === 'numazu_vert'),
            };
          });
          return JSON.stringify({ themes, walls });
        })();
        """

        guard let ctx = JSContext() else {
            throw GalleryError(message: "无法初始化壁纸目录解析环境", status: 0)
        }
        var jsError: String?
        ctx.exceptionHandler = { _, exc in
            jsError = exc?.toString() ?? "JavaScript 执行失败"
        }
        let resultValue = ctx.evaluateScript(script)
        if let jsError {
            throw GalleryError(message: "壁纸目录解析失败：\(jsError)", status: 0)
        }
        guard let jsonString = resultValue?.toString(),
              let data = jsonString.data(using: .utf8),
              let dict = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any] else {
            throw GalleryError(message: "壁纸目录数据格式异常", status: 0)
        }

        let themes = (dict["themes"] as? [[String: Any]] ?? []).compactMap { t -> (id: String, label: String)? in
            guard let id = t["id"] as? String, !id.isEmpty,
                  let label = t["label"] as? String, !label.isEmpty else { return nil }
            return (id, label)
        }
        let walls = dict["walls"] as? [[String: Any]] ?? []
        guard !walls.isEmpty else {
            throw GalleryError(message: "壁纸目录为空", status: 0)
        }
        return (themes, walls)
    }

    private static func stripModuleSyntax(_ source: String) -> String {
        var result: [String] = []
        var skippingMultiline = false
        for line in source.components(separatedBy: .newlines) {
            let trimmed = line.trimmingCharacters(in: .whitespaces)
            if skippingMultiline {
                if trimmed.contains(";") || trimmed.hasSuffix("}") {
                    skippingMultiline = false
                }
                continue
            }
            if trimmed.hasPrefix("import ") {
                if !trimmed.contains(";") && !trimmed.contains(" from ") {
                    skippingMultiline = true
                }
                continue
            }
            if trimmed.hasPrefix("export default ") { continue }
            if trimmed.hasPrefix("export {") {
                if !trimmed.contains("}") {
                    skippingMultiline = true
                }
                continue
            }
            if trimmed.hasPrefix("export const ") {
                result.append(line.replacingOccurrences(of: "export const ", with: "const "))
            } else if trimmed.hasPrefix("export function ") {
                result.append(line.replacingOccurrences(of: "export function ", with: "function "))
            } else if trimmed.hasPrefix("export let ") {
                result.append(line.replacingOccurrences(of: "export let ", with: "let "))
            } else {
                result.append(line)
            }
        }
        return result.joined(separator: "\n")
    }
}

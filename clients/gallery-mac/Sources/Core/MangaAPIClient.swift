import Foundation

/// 原生漫画服务端接口契约（前缀 /api/books/manga/），便于单测注入桩实现。
protocol MangaAPIProviding: AnyObject, Sendable {
    func fetchShelf() async throws -> [MangaBook]
    func saveOperation(_ op: MangaPendingOp) async throws
    func fetchCatalog(source: MangaSource, page: Int, query: String) async throws -> MangaCatalogPage
    func fetchInfo(bookID: Int) async throws -> MangaBookInfo
    func fetchChapters(bookID: Int) async throws -> [MangaChapter]
    func fetchPageCount(bookID: Int, chapterID: Int) async throws -> Int
    func fetchPageData(bookID: Int, chapterID: Int, page: Int) async throws -> Data
    func coverPath(bookID: Int) -> String
    func pagePath(bookID: Int, chapterID: Int, page: Int) -> String
}

/// 原生漫画 API 客户端：复用 GalleryAuthSessionProvider 同源会话 Cookie，零 WebKit。
final class MangaAPIClient: MangaAPIProviding, @unchecked Sendable {
    static let apiPrefix = "/api/books/manga/"

    private let baseURL: URL
    private let authProvider: (any GalleryAuthSessionProvider)?
    private let urlSession: URLSession

    init(
        baseURL: URL? = nil,
        authProvider: (any GalleryAuthSessionProvider)? = nil,
        urlSession: URLSession? = nil
    ) {
        self.authProvider = authProvider
        self.baseURL = baseURL ?? authProvider?.baseURL ?? GalleryAPI.shared.effectiveBaseURL
        self.urlSession = urlSession ?? GalleryAPI.shared.session
    }

    private var effectiveAuth: (any GalleryAuthSessionProvider)? {
        authProvider ?? GalleryAPI.shared.authProvider
    }

    private var effectiveBaseURL: URL {
        effectiveAuth?.baseURL ?? baseURL
    }

    func coverPath(bookID: Int) -> String {
        "\(Self.apiPrefix)\(bookID)/cover"
    }

    func pagePath(bookID: Int, chapterID: Int, page: Int) -> String {
        "\(Self.apiPrefix)\(bookID)/\(chapterID)/\(page)"
    }

    private func resolveURL(_ path: String) throws -> URL {
        guard let url = URL(string: path, relativeTo: effectiveBaseURL)?.absoluteURL else {
            throw GalleryError(message: "漫画接口地址无效", status: 0)
        }
        return url
    }

    private func buildRequest(path: String, method: String = "GET", jsonBody: [String: Any]? = nil) throws -> URLRequest {
        let url = try resolveURL(path)
        var req = URLRequest(url: url)
        req.httpMethod = method
        req.cachePolicy = .reloadIgnoringLocalCacheData
        effectiveAuth?.decorateRequest(&req)
        if method != "GET" {
            let origin = effectiveBaseURL.absoluteString.trimmingCharacters(in: CharacterSet(charactersIn: "/"))
            req.setValue(origin, forHTTPHeaderField: "Origin")
            req.setValue(origin + "/", forHTTPHeaderField: "Referer")
        }
        if let jsonBody {
            req.setValue("application/json", forHTTPHeaderField: "Content-Type")
            req.httpBody = try JSONSerialization.data(withJSONObject: jsonBody)
        }
        return req
    }

    private func perform(_ request: URLRequest) async throws -> (Data, HTTPURLResponse) {
        let data: Data
        let response: URLResponse
        do {
            (data, response) = try await urlSession.data(for: request)
        } catch {
            if (error as? URLError)?.code == .cancelled || error is CancellationError {
                throw error
            }
            throw GalleryError(message: "连不上箱庭", status: 0)
        }
        guard let http = response as? HTTPURLResponse else {
            throw GalleryError(message: "箱庭返回了无效响应", status: 0)
        }
        guard http.statusCode < 400 else {
            let obj = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any] ?? [:]
            let detail = obj["detail"] as? String ?? obj["error"] as? String
            if http.statusCode == 401 || http.statusCode == 403 {
                throw GalleryError(message: detail ?? "还没登录箱庭，请先登录账号", status: http.statusCode)
            }
            throw GalleryError(message: detail ?? "箱庭返回 \(http.statusCode)", status: http.statusCode)
        }
        return (data, http)
    }

    private func decodeJSON<T: Decodable>(_ type: T.Type, path: String) async throws -> T {
        let req = try buildRequest(path: path)
        let (data, _) = try await perform(req)
        do {
            return try JSONDecoder().decode(T.self, from: data)
        } catch {
            throw GalleryError(message: "漫画数据格式异常", status: 0)
        }
    }

    func fetchShelf() async throws -> [MangaBook] {
        let resp = try await decodeJSON(MangaShelfResponse.self, path: "\(Self.apiPrefix)shelf")
        return resp.items
    }

    func saveOperation(_ op: MangaPendingOp) async throws {
        let req = try buildRequest(
            path: "\(Self.apiPrefix)shelf/\(op.bookID)",
            method: "POST",
            jsonBody: op.requestBody()
        )
        _ = try await perform(req)
    }

    func fetchCatalog(source: MangaSource, page: Int, query: String) async throws -> MangaCatalogPage {
        let encoded = GalleryAPI.encodeQueryComponent(query)
        let path = "\(Self.apiPrefix)catalog/\(source.rawValue)/\(max(1, page))?q=\(encoded)"
        return try await decodeJSON(MangaCatalogPage.self, path: path)
    }

    func fetchInfo(bookID: Int) async throws -> MangaBookInfo {
        try await decodeJSON(MangaBookInfo.self, path: "\(Self.apiPrefix)\(bookID)/info")
    }

    func fetchChapters(bookID: Int) async throws -> [MangaChapter] {
        let resp = try await decodeJSON(MangaChaptersResponse.self, path: "\(Self.apiPrefix)\(bookID)/chapters")
        return resp.items
    }

    func fetchPageCount(bookID: Int, chapterID: Int) async throws -> Int {
        let resp = try await decodeJSON(MangaPageCountResponse.self, path: "\(Self.apiPrefix)\(bookID)/\(chapterID)")
        guard resp.count > 0 else {
            throw GalleryError(message: "这一话暂无可读页面", status: 0)
        }
        return resp.count
    }

    func fetchPageData(bookID: Int, chapterID: Int, page: Int) async throws -> Data {
        let req = try buildRequest(path: pagePath(bookID: bookID, chapterID: chapterID, page: page))
        let (data, http) = try await perform(req)
        let mime = (http.value(forHTTPHeaderField: "Content-Type") ?? "")
            .split(separator: ";")
            .first
            .map { String($0).trimmingCharacters(in: .whitespaces).lowercased() } ?? ""
        guard !data.isEmpty, mime.isEmpty || mime.hasPrefix("image/") else {
            throw GalleryError(message: "图源没有返回有效图片", status: 502)
        }
        return data
    }
}

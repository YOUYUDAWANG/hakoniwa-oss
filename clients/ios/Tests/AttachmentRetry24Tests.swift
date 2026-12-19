import UIKit
import XCTest
@testable import Hibi

private final class RetryImageProtocol: URLProtocol {
    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }
    override func startLoading() {
        let url = request.url!
        XCTAssertEqual(url.host, "art.invalid")
        XCTAssertEqual(request.httpMethod, "GET")
        XCTAssertTrue(url.path.hasPrefix("/api/t3/attachments/"))
        XCTAssertEqual(request.cachePolicy, .reloadIgnoringLocalCacheData)
        let token = request.value(forHTTPHeaderField: "Cookie") ?? ""
        let code = Int(token.split(separator: "=").last ?? "") ?? 200
        let data: Data
        switch token {
        case "hk_session=bad": data = Data("broken".utf8)
        default:
            let width = token == "hk_session=restored" ? 11 : 3
            let format = UIGraphicsImageRendererFormat()
            format.scale = 1
            data = UIGraphicsImageRenderer(size: CGSize(width: width, height: 5), format: format).pngData { draw in
                UIColor.blue.setFill()
                draw.fill(CGRect(x: 0, y: 0, width: width, height: 5))
            }
        }
        let response = HTTPURLResponse(url: url, statusCode: code, httpVersion: nil,
                                       headerFields: ["Content-Type": "image/png"])!
        client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
        if code == 200 { client?.urlProtocol(self, didLoad: data) }
        client?.urlProtocolDidFinishLoading(self)
    }
    override func stopLoading() {}
}

@MainActor
final class AttachmentRetry24Tests: XCTestCase {
    func testWorkshopRetryRevalidatesAndNeverFallsBackToAnotherSession() async throws {
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [RetryImageProtocol.self]
        let session = URLSession(configuration: config)
        defer { session.invalidateAndCancel() }
        let model = HakoniwaModel(appearanceMode: .light)
        let client = try LifeClient(server: "https://art.invalid", key: "", sessionToken: "first", session: session)
        model.client = client
        model.owner = true
        let id = UUID().uuidString
        func open(_ model: HakoniwaModel) async -> CGFloat? {
            await model.loadT3AttachmentImage(attachmentId: id, environmentId: "phone")?.size.width
        }
        let first = await open(model)
        XCTAssertEqual(first, 3)
        for token in ["503", "bad", "404", "403"] {
            client.sessionToken = token
            let failed = await open(model)
            XCTAssertNil(failed, token)
        }
        let other = HakoniwaModel(appearanceMode: .light)
        other.owner = true
        other.client = try LifeClient(server: "https://art.invalid", key: "", sessionToken: "403", session: session)
        let invisible = await open(other)
        XCTAssertNil(invisible)
        client.sessionToken = "restored"
        let fresh = await open(model)
        XCTAssertEqual(fresh, 11)
    }
}

import XCTest
@testable import Hibi

final class PortraitDecisionTests: XCTestCase {
    func testOwnerDecisionsMatchWebContractAndNeverShare() {
        XCTAssertEqual(PortraitDecision.confirm.payload, ["verdict": "confirm"])
        XCTAssertEqual(PortraitDecision.correct("  改成这一句。\n").payload, ["verdict": "correct", "words": "改成这一句。"])
        XCTAssertNil(PortraitDecision.correct(" \n").payload)
        XCTAssertEqual(PortraitDecision.drop.payload, ["verdict": "drop"])
    }

    @MainActor
    func testRejectedCorrectionStaysPendingWhileConfirmedWriteSurvivesOfflineRefresh() async throws {
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: dir) }
        let cache = LocalSnapshotCache(directory: dir)
        let data = Data(#"{"portrait":[{"id":41,"text":"甲"},{"id":42,"text":"乙"}]}"#.utf8)
        let life = HakoniwaModel(snapshotCache: cache)
        life.decide = try LifeJSON.decode(SpaceDecideSnapshot.self, from: data)
        cache.save(data, for: "decide")
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [PortraitDecisionProtocol.self]
        life.client = try LifeClient(server: "https://portrait.test", key: "", sessionToken: "test",
                                     session: URLSession(configuration: config))
        life.owner = true
        let failed = await life.decidePortrait(41, decision: .correct("改这一句"))
        XCTAssertFalse(failed)
        XCTAssertEqual(life.decide?.portrait.map(\.id), [41, 42])
        XCTAssertNotNil(cache.loadData(for: "decide"))
        let saved = await life.decidePortrait(42, decision: .correct("改这一句"))
        XCTAssertTrue(saved)
        XCTAssertEqual(life.decide?.portrait.map(\.id), [41])
        XCTAssertNil(cache.loadData(for: "decide"))
    }
}

private final class PortraitDecisionProtocol: URLProtocol {
    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }
    override func startLoading() {
        guard let url = request.url, url.host == "portrait.test", request.httpMethod == "POST", url.path == "/api/portrait/42" else {
            client?.urlProtocol(self, didFailWithError: URLError(.notConnectedToInternet))
            return
        }
        client?.urlProtocol(self, didReceive: HTTPURLResponse(url: url, statusCode: 200, httpVersion: nil, headerFields: nil)!, cacheStoragePolicy: .notAllowed)
        client?.urlProtocol(self, didLoad: Data(#"{"item":{"id":42,"status":"corrected"}}"#.utf8))
        client?.urlProtocolDidFinishLoading(self)
    }
    override func stopLoading() {}
}

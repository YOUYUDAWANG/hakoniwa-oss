import Foundation
import XCTest
@testable import Hibi

final class ChatControlReceiptTests: XCTestCase {
    @MainActor private func makeModel() throws -> HakoniwaModel {
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [ControlProtocol.self]
        let model = HakoniwaModel()
        model.owner = true
        model.client = try LifeClient(server: "https://control.invalid", key: "", sessionToken: "synthetic",
                                      session: URLSession(configuration: config))
        model.currentThread = ChatThreadSummary(id: 42, title: "合成")
        model.liveTurn = ChatLiveState(assistantID: 81, threadID: 42)
        model.running = true
        model.streamAlive = true
        model.activeStreamToken = UUID()
        model.draft = "只要夜景"
        return model
    }

    @MainActor private func held(_ action: String) async throws -> ControlProtocol {
        for _ in 0..<200 where ControlProtocol.pending == nil {
            try await Task.sleep(for: .milliseconds(5))
        }
        let req = try XCTUnwrap(ControlProtocol.pending)
        ControlProtocol.pending = nil
        XCTAssertEqual(req.request.url?.path, "/api/chat/messages/81/" + action)
        XCTAssertEqual(req.request.httpMethod, "POST")
        return req
    }

    @MainActor func testDelayedSteerCannotWipeNewDraftOrDuplicateStreamedText() async throws {
        let life = try makeModel()
        let task = Task { await life.steerTurn() }
        let req = try await held("steer")
        life.draft = "再核对下署名"
        life.liveTurn?.steers = ["只要夜景", "再加说明"]
        req.finish()
        _ = await task.value
        XCTAssertEqual(life.draft, "再核对下署名")
        XCTAssertEqual(life.liveTurn?.steers, ["只要夜景", "再加说明"])
    }

    @MainActor func testDelayedSteerDoesNotAffectAnotherConversation() async throws {
        let life = try makeModel()
        let task = Task { await life.steerTurn() }
        let req = try await held("steer")
        life.currentThread = ChatThreadSummary(id: 43, title: "另一个")
        life.activeStreamToken = UUID()
        life.liveTurn = ChatLiveState(assistantID: 82, threadID: 43)
        life.draft = "不要改这个"
        req.finish()
        _ = await task.value
        XCTAssertEqual(life.draft, "不要改这个")
        XCTAssertEqual(life.draftsByThread[43], "不要改这个")
        XCTAssertEqual(life.draftsByThread[42], "")
        XCTAssertEqual(life.liveTurn?.steers, [])
        XCTAssertEqual(life.sentTick, 0)
    }

    @MainActor func testSteerConfirmedAndRejected() async throws {
        let life = try makeModel()
        let first = Task { await life.steerTurn() }
        let ok = try await held("steer")
        ok.finish()
        _ = await first.value
        XCTAssertEqual(life.liveTurn?.steers, ["只要夜景"])
        XCTAssertEqual(life.draft, "")
        XCTAssertEqual(life.sentTick, 1)
        life.draft = "再加说明"
        let second = Task { await life.steerTurn() }
        let gone = try await held("steer")
        gone.finish(409)
        _ = await second.value
        XCTAssertEqual(life.draft, "再加说明")
        XCTAssertEqual(life.sentTick, 1)
        XCTAssertNotNil(life.error)
    }

    @MainActor func testCapturedInsertOnlyTargetsTappedMessage() async throws {
        let life = try makeModel()
        let target = try XCTUnwrap(life.liveTurn)
        life.draft = ""
        let task = Task { await life.steerTurn("只要夜景", for: target) }
        let req = try await held("steer")
        life.draft = "下一句"
        req.finish()
        let accepted = await task.value
        XCTAssertTrue(accepted)
        XCTAssertEqual(life.draft, "下一句")
        life.liveTurn = ChatLiveState(assistantID: 82, threadID: 42)
        let retargeted = await life.steerTurn("只要夜景", for: target)
        XCTAssertFalse(retargeted)
        XCTAssertNil(ControlProtocol.pending)
    }

    @MainActor func testStopFailureLeavesActualStreamAttached() async throws {
        let life = try makeModel()
        let token = life.activeStreamToken
        life.stopTurn()
        let req = try await held("stop")
        req.finish(503)
        for _ in 0..<200 where life.error == nil { try await Task.sleep(for: .milliseconds(5)) }
        XCTAssertNotNil(life.error)
        XCTAssertEqual(life.activeStreamToken, token)
        XCTAssertTrue(life.running && life.streamAlive)
        XCTAssertEqual(life.liveTurn?.assistantID, 81)
    }
}

private final class ControlProtocol: URLProtocol {
    @MainActor static var pending: ControlProtocol?
    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }
    override func startLoading() {
        guard request.httpMethod == "POST" else {
            client?.urlProtocol(self, didFailWithError: URLError(.unsupportedURL))
            return
        }
        Task { @MainActor in Self.pending = self }
    }
    func finish(_ status: Int = 200) {
        let response = HTTPURLResponse(url: request.url!, statusCode: status, httpVersion: nil, headerFields: nil)!
        client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
        let body = status == 200 ? #"{"ok":true,"steers":["只要夜景"]}"# : #"{"detail":"未接收"}"#
        client?.urlProtocol(self, didLoad: Data(body.utf8))
        client?.urlProtocolDidFinishLoading(self)
    }
    override func stopLoading() {}
}

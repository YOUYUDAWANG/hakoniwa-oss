import XCTest
@testable import Hibi

private final class LatestReadProtocol: URLProtocol {
    @MainActor static var respond: ((LatestReadProtocol) -> Void)?
    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }
    override func startLoading() { Task { @MainActor in Self.respond?(self) } }
    override func stopLoading() {}
    func finish(_ json: String) {
        let response = HTTPURLResponse(url: request.url!, statusCode: 200, httpVersion: nil, headerFields: nil)!
        client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
        client?.urlProtocol(self, didLoad: Data(json.utf8))
        client?.urlProtocolDidFinishLoading(self)
    }
}

@MainActor
final class ChatLatestReadTests: XCTestCase {
    func testLateDetailAndUnreadDoNotUndoNewerTurn() async throws {
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        let cache = LocalSnapshotCache(directory: dir)
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [LatestReadProtocol.self]
        let session = URLSession(configuration: config)
        defer {
            LatestReadProtocol.respond = nil
            session.invalidateAndCancel()
            try? FileManager.default.removeItem(at: dir)
        }
        let model = HakoniwaModel(snapshotCache: cache, appearanceMode: .light)
        model.owner = true
        model.selectedTab = .chat
        model.client = try LifeClient(server: "https://chat.invalid", key: "", sessionToken: "test", session: session)
        let old = #"{"thread":{"id":42,"pin":"main"},"messages":[{"id":1}]}"#
        let fresh = #"{"thread":{"id":42,"pin":"main"},"messages":[{"id":1},{"id":2,"role":"user"},{"id":3}]}"#
        let latest = try LifeJSON.decode(ChatThreadDetailResponse.self, from: Data(fresh.utf8))
        model.currentThread = latest.thread
        model.messages = [latest.messages[0]]
        for holdUnread in [false, true] {
            let gate = expectation(description: holdUnread ? "unread held" : "detail held")
            var pending: LatestReadProtocol?
            LatestReadProtocol.respond = { request in
                let path = request.request.url?.path
                let unread = path == "/api/chat/unread"
                if path != "/api/chat/threads/42" && !unread {
                    XCTFail("不应重开旧流")
                    request.finish("{}")
                } else if pending == nil, holdUnread == unread {
                    pending = request
                    gate.fulfill()
                } else if unread {
                    request.finish(#"{"threads":0}"#)
                } else if pending == nil {
                    request.finish(#"{"thread":{"id":42,"pin":"main"},"messages":[{"id":3,"status":"streaming"}]}"#)
                } else {
                    request.finish(fresh)
                }
            }
            let delayed = Task { await model.openThread(42, quiet: true) }
            await fulfillment(of: [gate], timeout: 3)
            let held = try XCTUnwrap(pending)
            if holdUnread {
                await model.openThread(42, quiet: true)
                held.finish(#"{"threads":7}"#)
            } else {
                // 接入真正的流处理入口，内存流不向外发送，也不触发系统小组件。
                let stream = AsyncThrowingStream<ChatSSEFrame, Error>.makeStream()
                model.consumeStream(stream.stream, initialThreadID: 42, initialAssistantID: nil)
                _ = model.applyFrame(.start(seq: 1, payload: ChatStartPayload(
                    thread: latest.thread, user: latest.messages[1], assistant: latest.messages[2])))
                _ = model.applyFrame(.error(seq: 2, message: latest.messages[2], detail: "合成终态"))
                model.activeStreamToken = nil
                model.streamTask?.cancel()
                stream.continuation.finish()
                model.running = false
                await model.pollActiveThreadSilently(settledThreadID: 42)
                held.finish(old)
            }
            let accepted = await delayed.value
            XCTAssertFalse(accepted)
            XCTAssertEqual(model.messages, latest.messages)
            XCTAssertEqual(model.unreadThreads, 0)
            XCTAssertFalse(model.running)
            XCTAssertEqual(cache.load(ChatThreadDetailResponse.self, for: "main_thread"), latest)
        }
    }
}

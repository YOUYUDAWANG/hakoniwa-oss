import XCTest
@testable import Shuxi

/// Only accepts the synthetic URLSession used by this suite. No app model or Keychain.
private final class CoReadingTransport: URLProtocol {
    @MainActor static var respond: ((CoReadingTransport) -> Void)?
    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }
    override func startLoading() {
        Task { @MainActor in Self.respond?(self) }
    }
    override func stopLoading() {}

    func finish(_ body: String) {
        let response = HTTPURLResponse(url: request.url!, statusCode: 200, httpVersion: nil, headerFields: nil)!
        client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
        client?.urlProtocol(self, didLoad: Data(body.utf8))
        client?.urlProtocolDidFinishLoading(self)
    }
}

@MainActor
final class CoReadingChatTests: XCTestCase {
    private let list = #"{"pinned":[{"id":23,"pin":"main"}],"threads":[{"id":24}]}"#
    private let history = #"{"thread":{"id":23,"pin":"main"},"messages":[{"id":10}]}"#
    private let start = "event: start\n" + #"data: {"thread":{"id":23},"user":{"id":20,"role":"user"},"assistant":{"id":21}}"# + "\n\n"
    private let done = "event: done\n" + #"data: {"message":{"id":21,"parts":[{"type":"text","text":"答复"}]}}"# + "\n\n"

    private func make(_ handler: @escaping (CoReadingTransport) -> Void) throws -> (CoReadingChat, LifeClient) {
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [CoReadingTransport.self]
        config.timeoutIntervalForRequest = 5
        config.httpShouldSetCookies = false
        let client = try LifeClient(server: "https://test.invalid", key: "", sessionToken: "synthetic",
                                    session: URLSession(configuration: config))
        CoReadingTransport.respond = handler
        let chat = CoReadingChat()
        chat.bind(client: client, prefill: "A") { true }
        return (chat, client)
    }

    func testNewTextWhileResolvingMainStaysInEditor() async throws {
        defer { CoReadingTransport.respond = nil }
        var held: CoReadingTransport?
        var sent = 0
        let (chat, _) = try make { [self] request in
            if request.request.httpMethod == "POST" {
                sent += 1
                request.finish(start + done)
            } else { held = request }
        }
        let send = try XCTUnwrap(chat.send(bookID: 47, title: "书", chapter: "章", quote: "段"))
        for _ in 0..<200 where held == nil { try await Task.sleep(for: .milliseconds(10)) }
        chat.inputText = "B"
        try XCTUnwrap(held).finish(list)
        await send.value
        XCTAssertEqual(sent, 1)
        XCTAssertEqual(chat.inputText, "B")
        XCTAssertEqual(chat.messages.map(\.id), [20, 21])
    }

    func testNewInputAndLateHistory() async throws {
        defer { CoReadingTransport.respond = nil }
        var reads = 0, sent: [String] = []
        var held: CoReadingTransport?
        let (chat, _) = try make { [self] request in
            if request.request.httpMethod == "POST" {
                sent.append(request.request.url!.path)
                request.finish(start + done)
            } else if request.request.url?.path == "/api/chat/threads" {
                reads += 1
                request.finish(list)
            } else { held = request }
        }
        let loading = Task { await chat.refresh() }
        for _ in 0..<200 where held == nil { try await Task.sleep(for: .milliseconds(10)) }
        let send = try XCTUnwrap(chat.send(bookID: 47, title: "书", chapter: "章", quote: "段"))
        chat.inputText = "B"
        XCTAssertNil(chat.send(bookID: 47, title: "书", chapter: "章", quote: "段"))
        await send.value
        XCTAssertEqual(chat.messages.map(\.id), [20, 21])
        try XCTUnwrap(held).finish(history)
        await loading.value
        XCTAssertEqual(chat.messages.map(\.id), [10, 20, 21])
        XCTAssertEqual(sent, ["/api/chat/threads/23/messages"])
        XCTAssertEqual(reads, 1)
        XCTAssertEqual(chat.handoffURL?.absoluteString, "hakoniwa://chat?thread=23")
        XCTAssertEqual(chat.inputText, "B")
    }

    func testMissingMainNeverSendsToAnotherThread() async throws {
        defer { CoReadingTransport.respond = nil }
        var sent = 0
        let (chat, _) = try make { request in
            if request.request.httpMethod == "POST" { sent += 1 }
            request.finish(#"{"pinned":[],"threads":[{"id":24}]}"#)
        }
        let send = try XCTUnwrap(chat.send(bookID: 47, title: "书", chapter: "章", quote: "段"))
        chat.inputText = "B"
        await send.value
        XCTAssertNil(chat.handoffURL)
        XCTAssertEqual(sent, 0)
        XCTAssertEqual(chat.inputText, "B")
        XCTAssertEqual(chat.previousDraft, "A")
    }

    func testAmbiguousFailureAndAcceptedDisconnectRefreshWithoutResending() async throws {
        defer { CoReadingTransport.respond = nil }
        for accepted in [false, true] {
            var sent = 0
            let (chat, _) = try make { [self] request in
                if request.request.httpMethod == "POST" {
                    sent += 1
                    if accepted { request.finish(start) }
                    else { request.client?.urlProtocol(request, didFailWithError: URLError(.networkConnectionLost)) }
                } else {
                    request.finish(request.request.url?.path == "/api/chat/threads" ? list : history)
                }
            }
            await chat.send(bookID: 47, title: "书", chapter: "章", quote: "段")?.value
            XCTAssertEqual(chat.inputText, accepted ? "" : "A")
            XCTAssertEqual(chat.streamError?.contains("未确认"), !accepted)
            await chat.refresh()
            XCTAssertEqual(sent, 1)
        }
    }

    func testSessionSwitchInvalidatesEvenOnSameClient() async throws {
        defer { CoReadingTransport.respond = nil }
        var sent = 0
        var held: CoReadingTransport?
        let (chat, client) = try make { request in
            if request.request.httpMethod == "POST" { sent += 1 }
            held = request
        }
        let send = try XCTUnwrap(chat.send(bookID: 47, title: "书", chapter: "章", quote: "段"))
        for _ in 0..<200 where held == nil { try await Task.sleep(for: .milliseconds(10)) }
        client.sessionToken = "new-synthetic"
        try XCTUnwrap(held).finish(list)
        await send.value
        XCTAssertFalse(chat.isCurrent)
        XCTAssertNil(chat.handoffURL)
        XCTAssertEqual(chat.inputText, "")
        XCTAssertEqual(sent, 0)
    }

    func testStreamBindsCredentialBeforeAsyncWorkAndReopenUsesNewIdentity() async throws {
        defer { CoReadingTransport.respond = nil }
        var credentials: [String] = []
        let (chat, client) = try make { [self] request in
            if request.request.httpMethod == "POST" {
                credentials.append(request.request.value(forHTTPHeaderField: "Cookie") ?? "")
                request.finish(start + done)
            } else { request.finish(list) }
        }
        let first = client.streamChat("api/chat/threads/23/messages", json: ["text": "A"])
        client.sessionToken = "new-synthetic"
        for try await _ in first {}
        XCTAssertFalse(chat.isCurrent)
        XCTAssertNil(chat.send(bookID: 47, title: "书", chapter: "章", quote: "段"))
        let next = CoReadingChat()
        next.bind(client: client, prefill: "B") { true }
        await next.send(bookID: 51, title: "新书", chapter: "章", quote: "新段")?.value
        XCTAssertEqual(credentials, ["hk_session=synthetic", "hk_session=new-synthetic"])
        XCTAssertEqual(next.messages.map(\.id), [20, 21])
    }
}

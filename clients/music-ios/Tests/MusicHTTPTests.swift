import AVFoundation
import Foundation
import XCTest
@testable import Yinqi

final class MusicHTTPTests: XCTestCase {
    func testPreciseTimingIsOnlyEnabledForOriginalFLACRegardlessOfSource() {
        for source in [StreamSource.direct, .hakoniwa] {
            for variant in [StreamVariant.original, .apple, .saver] {
                let target = StreamTarget(url: MusicHTTP.server, source: source, variant: variant,
                                          profile: .saver, resolutionMS: 1)
                for suffix in [nil, "FLAC", "flac", "mp3", "m4a", "opus", "ogg"] {
                    let options = target.assetOptions(for: testSong("sample", suffix: suffix))
                    let expected: Bool? = variant == .original && suffix?.lowercased() == "flac" ? true : nil
                    XCTAssertEqual(options[AVURLAssetPreferPreciseDurationAndTimingKey] as? Bool, expected,
                                   "\(source) / \(variant) / \(suffix ?? "-")")
                }
            }
        }
    }

    func testOnlyAuthorizedRangeAndUAAreSentAndRedirectsCarryNoCookie() async throws {
        let client = makeClient()
        for status in [301, 302, 303, 307, 308] {
            let target = try await client.resolve("redirect-\(status)", profile: .saver, token: testSession)
            XCTAssertEqual(target.url.absoluteString, signedLink)
            XCTAssertEqual(target.source, .direct)
            XCTAssertEqual(target.variant, .apple)
            XCTAssertEqual(target.profile, .saver)
            let options = target.assetOptions(for: testSong("redirect"))
            XCTAssertEqual(options.keys.sorted(), [AVURLAssetHTTPUserAgentKey])
            XCTAssertEqual(options[AVURLAssetHTTPUserAgentKey] as? String, MusicHTTP.userAgent)
            #if os(macOS)
            XCTAssertTrue(MusicHTTP.userAgent.contains("macOS"))
            #else
            XCTAssertTrue(MusicHTTP.userAgent.contains("iOS"))
            #endif
            XCTAssertFalse(MusicHTTP.userAgent.contains("AppleWebKit"))
        }
    }

    func testWhenServerReturnsAnAudioBodyOnlyHeadersAreNeededAndCookieIsHostScoped() async throws {
        let client = makeClient()
        for status in [200, 206] {
            let id = "file-\(status)"
            let target = try await client.resolve(id, profile: .ios, token: testSession)
            XCTAssertEqual(target.source, .hakoniwa)
            XCTAssertEqual(target.url.host, MusicHTTP.server.host)
            XCTAssertEqual(target.url.path, "/api/music/stream/\(id)")
            XCTAssertEqual(target.variant, status == 200 ? .original : .saver)
            let options = target.assetOptions(for: testSong(id))
            let cookies = try XCTUnwrap(options[AVURLAssetHTTPCookiesKey] as? [HTTPCookie])
            let cookie = try XCTUnwrap(cookies.first)
            XCTAssertEqual(cookies.count, 1)
            XCTAssertEqual(cookie.name, "hk_session")
            XCTAssertEqual(cookie.value, testSession)
            XCTAssertEqual(cookie.domain, MusicHTTP.server.host)
            XCTAssertEqual(cookie.path, "/api/music/stream/")
            XCTAssertTrue(cookie.isSecure)
            XCTAssertEqual(options[AVURLAssetHTTPUserAgentKey] as? String, MusicHTTP.userAgent)
        }
    }

    func testInvalidRedirectsAndHTTPFailures() async {
        let client = makeClient()
        let cases: [(String, MusicHTTPError)] = [
            ("missing-location", .invalidRedirect), ("insecure", .invalidRedirect),
            ("userinfo", .invalidRedirect), ("unsupported-redirect", .status(300)),
            ("partial-status", .status(204)), ("unauthorized", .status(401)), ("upstream-error", .status(502))
        ]
        for (id, expected) in cases {
            do {
                _ = try await client.resolve(id, profile: .ios, token: testSession)
                XCTFail("应拒绝 \(id)")
            } catch {
                XCTAssertEqual(error as? MusicHTTPError, expected, id)
            }
        }
    }

    func testCoverMayFollowSameOriginButRejectsCrossOriginRedirect() async throws {
        let client = makeClient()
        let cover = try await client.cover("local", size: 640, token: testSession)
        XCTAssertEqual(cover, Data("cover".utf8))
        do {
            _ = try await client.cover("foreign", size: 640, token: testSession)
            XCTFail("应拒绝跨主机跳转")
        } catch {
            XCTAssertEqual((error as? URLError)?.code, .cancelled)
        }
    }

    func testProbeLogContainsOnlyHostAndNumericErrorDetails() async throws {
        let target = try await makeClient().resolve("redirect-302", profile: .saver, token: testSession)
        let error = NSError(domain: NSURLErrorDomain, code: -1009, userInfo: [
            NSURLErrorFailingURLErrorKey: URL(string: signedLink)!,
            NSLocalizedDescriptionKey: "Cookie: hk_session=\(testSession)"
        ])
        let record = ProbeRecord(event: .error, song: nil, target: target, duration: .infinity, position: .nan,
                                 sampleRate: 48_000, outputPorts: ["BluetoothA2DPOutput"], network: .wifi,
                                 visibility: .background, error: error)
        let data = try JSONEncoder().encode(record)
        let json = try XCTUnwrap(JSONSerialization.jsonObject(with: data) as? [String: Any])
        XCTAssertEqual(json["host"] as? String, "cdn.example.test")
        XCTAssertEqual(json["position"] as? Double, 0)
        XCTAssertNil(json["playerDuration"])
        XCTAssertEqual((json["error"] as? [String: Any])?["code"] as? Int, -1009)
        XCTAssertEqual((json["error"] as? [String: Any])?["domain"] as? String, NSURLErrorDomain)
        let output = String(decoding: data, as: UTF8.self)
        for secret in [testSession, "hk_session", "private-track", "signed-query", "https://"] {
            XCTAssertFalse(output.contains(secret))
        }
        XCTAssertEqual(ProbeError(NSError(domain: signedLink, code: 7)).domain, "other")
    }

    func testRedirectAudioMetadataExtractsMimeWithoutMarkingNativeM4AAsIndexed() async throws {
        let client = makeClient()
        let flac = try await client.resolve("redirect-flac", profile: .ios, token: testSession)
        XCTAssertEqual(flac.source, .direct)
        XCTAssertEqual(flac.mimeType, "audio/flac")
        XCTAssertFalse(flac.isMP4Indexed)
        XCTAssertEqual(
            flac.assetOptions(for: testSong("redirect-flac", suffix: nil))[AVURLAssetPreferPreciseDurationAndTimingKey] as? Bool,
            true
        )

        let m4a = try await client.resolve("redirect-m4a", profile: .ios, token: testSession)
        XCTAssertEqual(m4a.source, .direct)
        XCTAssertEqual(m4a.mimeType, "audio/mp4")
        XCTAssertFalse(m4a.isMP4Indexed, "302 redirect to native M4A must not be tagged as server-indexed MP4")

        let suffixOnly = try await client.resolve("redirect-suffix-only", profile: .ios, token: testSession)
        XCTAssertEqual(suffixOnly.mimeType, "audio/flac")
        XCTAssertFalse(suffixOnly.isMP4Indexed)
    }

    private func makeClient() -> MusicHTTP {
        let configuration = URLSessionConfiguration.ephemeral
        configuration.protocolClasses = [StreamProtocolStub.self]
        return MusicHTTP(configuration: configuration)
    }
}

private let testSession = "test-session-value"
private let signedLink = "https://cdn.example.test/private-track?key=signed-query"

private final class StreamProtocolStub: URLProtocol, @unchecked Sendable {
    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }

    override func startLoading() {
        guard let url = request.url else { return }
        guard url.host == MusicHTTP.server.host else {
            // A followed redirect would reach this branch and change the observed status.
            respond(418)
            return
        }
        guard request.httpMethod == "GET", request.value(forHTTPHeaderField: "Cookie") == "hk_session=\(testSession)",
              request.value(forHTTPHeaderField: "User-Agent") == MusicHTTP.userAgent else {
            respond(400)
            return
        }
        if url.path == "/api/music/cover/local" {
            redirect(to: "https://hakoniwa.example.com/static/cover.webp")
            return
        }
        if url.path == "/api/music/cover/foreign" {
            redirect(to: signedLink)
            return
        }
        if url.path == "/static/cover.webp" {
            respond(200, body: Data("cover".utf8))
            return
        }
        guard request.value(forHTTPHeaderField: "Range") == "bytes=0-1" else {
            respond(400)
            return
        }

        let item = url.lastPathComponent
        let profile = URLComponents(url: url, resolvingAgainstBaseURL: false)?.queryItems?.first { $0.name == "profile" }?.value
        switch item {
        case "redirect-301", "redirect-302", "redirect-303", "redirect-307", "redirect-308":
            guard profile == "ios-saver", let status = Int(item.suffix(3)) else { respond(400); return }
            redirect(to: signedLink, status: status, fields: ["X-Music-Variant": "apple"])
        case "redirect-flac":
            guard profile == "ios" else { respond(400); return }
            redirect(to: signedLink, status: 302, fields: [
                "X-Music-Variant": "original",
                "X-Music-Suffix": "flac",
                "Content-Type": "audio/flac"
            ])
        case "redirect-m4a":
            guard profile == "ios" else { respond(400); return }
            redirect(to: signedLink, status: 302, fields: [
                "X-Music-Variant": "original",
                "X-Music-Suffix": "m4a",
                "Content-Type": "audio/mp4"
            ])
        case "redirect-suffix-only":
            guard profile == "ios" else { respond(400); return }
            redirect(to: signedLink, status: 302, fields: [
                "X-Music-Variant": "original",
                "X-Music-Suffix": "flac"
            ])
        case "file-200", "file-206":
            guard profile == "ios", let status = Int(item.suffix(3)) else { respond(400); return }
            // CFNetwork gets the content type without any of the audio body.
            var fields = ["Content-Type": "audio/flac", "Content-Length": "35000000"]
            if status == 206 {
                fields["Content-Length"] = "2"
                fields["Content-Range"] = "bytes 0-1/35000000"
                fields["X-Music-Variant"] = "saver"
            }
            respond(status, fields: fields, finish: false)
        case "missing-location": respond(302)
        case "insecure": respond(302, fields: ["Location": "http://cdn.example.test/audio"])
        case "userinfo": respond(302, fields: ["Location": "https://u:p@cdn.example.test/audio"])
        case "unsupported-redirect": respond(300, fields: ["Location": signedLink])
        case "partial-status": respond(204)
        case "unauthorized": respond(401)
        case "upstream-error": respond(502)
        default: respond(404)
        }
    }

    override func stopLoading() {}

    private func redirect(to location: String, status: Int = 302, fields: [String: String] = [:]) {
        let response = HTTPURLResponse(url: request.url!, statusCode: status, httpVersion: "HTTP/1.1",
                                       headerFields: fields.merging(["Location": location]) { _, replacement in replacement })!
        var destination = request
        destination.url = URL(string: location)
        client?.urlProtocol(self, wasRedirectedTo: destination, redirectResponse: response)
    }

    private func respond(_ status: Int, fields: [String: String] = [:], body: Data? = nil, finish: Bool = true) {
        let response = HTTPURLResponse(url: request.url!, statusCode: status, httpVersion: "HTTP/1.1", headerFields: fields)!
        client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
        if let body { client?.urlProtocol(self, didLoad: body) }
        if finish { client?.urlProtocolDidFinishLoading(self) }
    }
}

extension MusicHTTPTests {
    private func artworkClient() -> MusicHTTP {
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [ArtworkProtocolStub.self]
        return MusicHTTP(server: URL(string: "https://art.invalid")!, configuration: config)
    }

    func testArtLostResponseReopenQueueCancelAndExplicitRetry() async throws {
        let song = Song(id: "sample", title: "日暮", artist: "测试", album: "")
        do {
            _ = try await artworkClient().submitSongArtBatch(song: song, subjects: ["song"], styles: ["film"],
                count: 1, size: "1536x1024", clientToken: "opt-first", token: "lost")
            XCTFail("断线时不能返回成功")
        } catch let error as URLError { XCTAssertEqual(error.code, .networkConnectionLost) }

        let reopened = artworkClient()
        let record = try await reopened.fetchSongArtImages(songID: song.id, token: "reopen")
        let job = try XCTUnwrap(record.queue.first)
        XCTAssertEqual(job.clientToken, "opt-first")
        XCTAssertEqual(job.orientation, "landscape")
        let cancel = try await reopened.cancelSongArtQueue(itemID: job.id, token: "reopen")
        XCTAssertEqual(cancel.ok, true)
        let cleared = try await reopened.fetchSongArtImages(songID: song.id, token: "cleared")
        XCTAssertTrue(cleared.queue.isEmpty)
        let retry = try await reopened.submitSongArtBatch(song: song, subjects: ["song"], styles: ["film"],
            count: 1, size: "1536x1024", clientToken: "opt-second", token: "cleared")
        XCTAssertEqual(retry.started, 1)
        let rejected = try await reopened.submitSongArtBatch(song: song, subjects: ["song"], styles: ["film"],
            count: 1, token: "rejected")
        XCTAssertEqual(rejected.ok, false)
    }

    func testArtUndeployedEndpointAndNumberedPages() async throws {
        let http = artworkClient()
        do {
            _ = try await http.fetchSongArtStories(songID: "sample", orientation: "landscape", token: "absent")
            XCTFail("缺少故事服务时不能报告成功")
        } catch let error as MusicHTTPError { XCTAssertEqual(error, .status(404)) }
        let first = try await http.fetchSongArtGallery(orientation: "landscape", limit: 90, token: "read")
        XCTAssertEqual(first.items.count, 90)
        let second = try await http.fetchSongArtGallery(orientation: "landscape", limit: 90,
            offset: try XCTUnwrap(first.nextOffset), token: "read")
        XCTAssertEqual(Set((first.items + second.items).map(\.id)).count, 165)
        XCTAssertNil(second.nextOffset)
    }
}

private final class ArtworkProtocolStub: URLProtocol, @unchecked Sendable {
    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }
    override func stopLoading() {}
    override func startLoading() {
        guard let url = request.url, url.host == "art.invalid" else {
            client?.urlProtocol(self, didFailWithError: URLError(.badURL))
            return
        }
        let scenario = request.value(forHTTPHeaderField: "Cookie") ?? ""
        var code = 200
        var body: [String: Any] = [:]
        switch url.lastPathComponent {
        case "batch":
            if scenario.hasSuffix("lost") {
                client?.urlProtocol(self, didFailWithError: URLError(.networkConnectionLost))
                return
            }
            body = scenario.hasSuffix("rejected") ? ["ok": false, "error": "busy"] : ["ok": true, "started": 1]
        case "images":
            let job = ["id": "job-1", "song_id": "sample", "client_token": "opt-first", "orientation": "landscape", "state": "running"]
            body = ["ok": true, "images": [], "queue": scenario.hasSuffix("cleared") ? [] : [job]]
        case "cancel": body = ["ok": true, "canceled": "job-1"]
        case "gallery":
            let params = URLComponents(url: url, resolvingAgainstBaseURL: false)?.queryItems ?? []
            let offset = Int(params.first { $0.name == "offset" }?.value ?? "") ?? 0
            let end = min(165, offset + 90)
            let items: [[String: Any]] = (offset..<end).map { i in
                ["image_id": i+1, "song_id": "s", "title": "测试", "artist": "", "album": "", "url": "/art/\(i)", "starred": false, "orientation": "landscape"]
            }
            body = ["items": items, "total": 165]
            if end < 165 { body["next_offset"] = end }
        default: code = 404
        }
        let response = HTTPURLResponse(url: url, statusCode: code, httpVersion: "HTTP/1.1", headerFields: nil)!
        client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
        client?.urlProtocol(self, didLoad: try! JSONSerialization.data(withJSONObject: body))
        client?.urlProtocolDidFinishLoading(self)
    }
}

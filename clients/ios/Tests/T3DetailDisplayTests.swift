import XCTest
@testable import Hibi

@MainActor
final class T3DetailDisplayTests: XCTestCase {
    private func snapshot(_ text: String, diff: String? = nil) -> T3ThreadDetailResponse {
        let meta = T3ThreadSummary(threadId: "t", environmentId: "mac", title: "核对",
                                   status: "running", activeRunId: "r", updatedAt: "2026-12-12T05:06:10Z")
        return T3ThreadDetailResponse(
            meta: meta, git: diff.map { T3GitSnapshot(cwd: "/fixture", branch: "test", diffExcerpt: $0, filesChanged: ["a"]) },
            runs: [T3RunSummary(id: "r", ordinal: 1, status: "running")],
            messages: [T3ThreadMessage(id: "m", role: "assistant", text: text, runId: "r")]
        )
    }

    func testSlowGETOnlyAddsDiffAfterStreamAdvanced() throws {
        let base = snapshot("一")
        let stream = snapshot("一二")
        var late = snapshot("一", diff: "+a")
        late.sampledAt = "2026-12-12T05:06:20Z"
        let merged = try XCTUnwrap(late.forThreadDisplay(over: stream, requestBase: base, includeDiff: true))
        XCTAssertEqual(merged.messages, stream.messages)
        XCTAssertEqual(merged.git, late.git)
        XCTAssertNil(base.forThreadDisplay(over: stream, requestBase: base))
        let advanced = snapshot("一二三", diff: "+b")
        XCTAssertEqual(advanced.forThreadDisplay(over: stream, requestBase: base, includeDiff: true), advanced)
        XCTAssertNil(late.forThreadDisplay(over: advanced, requestBase: base, includeDiff: true))
    }

    func testScrollingPreservesPendingDiffAcrossLightFrames() throws {
        let screen = snapshot("一", diff: "old")
        let full = snapshot("一", diff: "+a")
        var pending = full.forThreadDisplay(over: screen, requestBase: screen, includeDiff: true)
        for frame in [snapshot("一二"), snapshot("一二三", diff: "")] {
            pending = frame.forThreadDisplay(over: pending ?? screen)
            XCTAssertEqual(pending?.git, full.git)
            XCTAssertEqual(pending?.messages, frame.messages)
        }
        let cleared = snapshot("一二三")
        XCTAssertNil(cleared.forThreadDisplay(over: pending, requestBase: pending, includeDiff: true)?.git)
    }

    func testNeverAttachLateDiffToAnotherRunDeviceOrRevision() {
        let base = snapshot("一")
        let late = snapshot("一", diff: "+a")
        var next = snapshot("一二")
        var device = next, revision = next
        next.meta.activeRunId = "r2"
        device.meta.environmentId = "wsl"
        revision.meta.updatedAt = "2026-12-12T05:06:11Z"
        for newer in [next, device, revision] {
            XCTAssertNil(late.forThreadDisplay(over: newer, requestBase: base, includeDiff: true))
            XCTAssertNil(newer.forThreadDisplay(over: late)?.git)
        }
    }
}

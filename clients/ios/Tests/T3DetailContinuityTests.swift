import XCTest
@testable import Hibi

final class T3DetailContinuityTests: XCTestCase {
    @MainActor func testThreadCacheNeverSelectsDifferentMachineOrGuessesBetweenTwo() {
        let life = HakoniwaModel()
        for device in ["mac", "wsl"] {
            XCTAssertNil(life.cachedT3ThreadDetail(threadId: "same", environmentId: device))
            life.cacheT3ThreadDetail(T3ThreadDetailResponse(
                meta: T3ThreadSummary(threadId: "same", environmentId: device, title: device)))
            XCTAssertEqual(life.cachedT3ThreadDetail(threadId: "same", environmentId: device)?.meta.title, device)
            XCTAssertEqual(life.cachedT3ThreadDetail(threadId: "same")?.meta.title, device == "mac" ? "mac" : nil)
        }
    }

    @MainActor func testOlderDetailCannotReviveStoppedRunOrReplaceNextRun() {
        let life = HakoniwaModel()
        func snapshot(_ id: String, _ status: String, second: Int) -> T3ThreadDetailResponse {
            let meta = T3ThreadSummary(threadId: "same", environmentId: "mac", title: "展签",
                                       status: status, activeRunId: status == "running" ? id : "",
                                       updatedAt: "2026-12-12T01:03:\(second)Z")
            return T3ThreadDetailResponse(meta: meta, runs: [T3RunSummary(id: id, ordinal: 1, status: status)])
        }
        life.cacheT3ThreadDetail(snapshot("old", "interrupted", second: 12))
        for second in [10, 12] {
            var late = snapshot("old", "running", second: second)
            late.sampledAt = "2026-12-12T01:03:19Z"
            life.cacheT3ThreadDetail(late)
            XCTAssertEqual(life.cachedT3ThreadDetail(threadId: "same", environmentId: "mac")?.meta.status, "interrupted")
        }
        life.cacheT3ThreadDetail(snapshot("new", "running", second: 12))
        life.cacheT3ThreadDetail(snapshot("old", "completed", second: 11))
        XCTAssertEqual(life.cachedT3ThreadDetail(threadId: "same", environmentId: "mac")?.meta.activeRunId, "new")
    }

    @MainActor func testKnownRunCannotDisappearAtSameTimestamp() {
        verifyHistoryCut("2026-12-12T01:00:00.123Z")
    }

    @MainActor func testKnownRunCannotDisappearWithoutTimestamp() {
        verifyHistoryCut("")
    }

    @MainActor private func verifyHistoryCut(_ incomingTime: String) {
        let life = HakoniwaModel()
        let active = T3ThreadSummary(threadId: "same", environmentId: "mac", title: "展签",
                                     status: "running", activeRunId: "B", updatedAt: "2026-12-12T01:00:00.123Z")
        let first = T3RunSummary(id: "A", ordinal: 1, status: "completed")
        let second = T3RunSummary(id: "B", ordinal: 2, status: "running")
        let current = T3ThreadDetailResponse(meta: active, runs: [first, second])
        XCTAssertTrue(life.cacheT3ThreadDetail(current))
        var terminal = active
        terminal.updatedAt = incomingTime
        terminal.status = "completed"
        terminal.activeRunId = ""
        let late = T3ThreadDetailResponse(sampledAt: "2026-12-12T01:01:00Z", meta: terminal, runs: [first])
        XCTAssertFalse(life.cacheT3ThreadDetail(late))
        XCTAssertEqual(life.cachedT3ThreadDetail(threadId: "same", environmentId: "mac")?.meta.activeRunId, "B")

        terminal.status = "interrupted"
        let stopped = T3RunSummary(id: "B", ordinal: 1, status: "interrupted")
        XCTAssertTrue(life.cacheT3ThreadDetail(T3ThreadDetailResponse(meta: terminal, runs: [stopped])))
        XCTAssertFalse(life.cacheT3ThreadDetail(current))
        var next = active
        next.activeRunId = "C"
        let fresh = T3RunSummary(id: "C", ordinal: 1, status: "running")
        XCTAssertTrue(life.cacheT3ThreadDetail(T3ThreadDetailResponse(meta: next, runs: [fresh])))
        XCTAssertEqual(life.cachedT3ThreadDetail(threadId: "same", environmentId: "mac")?.meta.activeRunId, "C")
    }

    @MainActor func testSameCompletedResultCanGainAttachmentAfterHistoryCut() {
        let life = HakoniwaModel()
        let meta = T3ThreadSummary(threadId: "same", environmentId: "mac", title: "展签", status: "completed")
        let history = ["A", "B", "C"].enumerated().map { T3RunSummary(id: $0.element, ordinal: $0.offset + 1) }
        let result = T3ThreadMessage(id: "m", role: "assistant", text: "夜景版", runId: "C")
        XCTAssertTrue(life.cacheT3ThreadDetail(T3ThreadDetailResponse(meta: meta, runs: history, messages: [result])))
        let stale = T3ThreadDetailResponse(meta: meta, runs: [history[0]])
        XCTAssertFalse(life.cacheT3ThreadDetail(stale))
        var ready = result
        ready.attachments = [T3MessageAttachment(id: "synthetic")]
        let cut = T3ThreadDetailResponse(meta: meta, runs: [T3RunSummary(id: "C", ordinal: 1)], messages: [ready])
        XCTAssertTrue(life.cacheT3ThreadDetail(cut))
        XCTAssertFalse(life.cacheT3ThreadDetail(stale))
        XCTAssertEqual(life.cachedT3ThreadDetail(threadId: "same", environmentId: "mac")?.messages, [ready])
    }

    @MainActor func testDisjointFinishedRunNeedsNewerCreationOrSharedHistory() {
        let life = HakoniwaModel()
        let early = "2026-12-12T01:01:00Z"
        let late = "2026-12-12T01:02:00Z"
        var meta = T3ThreadSummary(threadId: "same", environmentId: "mac", title: "展签", status: "completed")
        let current = T3RunSummary(id: "C", ordinal: 1, createdAt: early)
        XCTAssertTrue(life.cacheT3ThreadDetail(T3ThreadDetailResponse(meta: meta, runs: [current])))
        meta.updatedAt = late
        meta.activeRunStartedAt = late
        for stamp in ["", "invalid", early] {
            let old = T3RunSummary(id: "A", ordinal: 1, createdAt: stamp, completedAt: late)
            XCTAssertFalse(life.cacheT3ThreadDetail(T3ThreadDetailResponse(meta: meta, runs: [old])))
        }
        let fresh = T3RunSummary(id: "D", ordinal: 1, createdAt: late)
        XCTAssertTrue(life.cacheT3ThreadDetail(T3ThreadDetailResponse(meta: meta, runs: [fresh])))
        XCTAssertFalse(life.cacheT3ThreadDetail(T3ThreadDetailResponse(meta: meta, runs: [current])))
        let next = T3RunSummary(id: "E", ordinal: 2)
        XCTAssertTrue(life.cacheT3ThreadDetail(T3ThreadDetailResponse(meta: meta, runs: [fresh, next])))
    }

    @MainActor func testClippedStoppedRunDoesNotReviveEarlierCompletedRun() {
        for stamp in ["2026-12-12T01:00:00Z", ""] {
            let life = HakoniwaModel()
            func snapshot(_ id: String, stopped: Bool = false, device: String = "mac") -> T3ThreadDetailResponse {
                let status = stopped ? "interrupted" : "running"
                let meta = T3ThreadSummary(threadId: "same", environmentId: device, title: "展签",
                                           status: status, activeRunId: stopped ? "" : id, updatedAt: stamp)
                return T3ThreadDetailResponse(meta: meta, runs: [T3RunSummary(id: id, ordinal: 1, status: status)])
            }
            var first = snapshot("B")
            first.runs[0].ordinal = 2
            first.runs.insert(T3RunSummary(id: "A", ordinal: 1, status: "completed"), at: 0)
            XCTAssertTrue(life.cacheT3ThreadDetail(first))
            let stopped = snapshot("B", stopped: true)
            XCTAssertTrue(life.cacheT3ThreadDetail(stopped))
            XCTAssertFalse(life.cacheT3ThreadDetail(snapshot("A")))
            XCTAssertEqual(life.cachedT3ThreadDetail(threadId: "same", environmentId: "mac"), stopped)
            XCTAssertTrue(life.cacheT3ThreadDetail(snapshot("A", device: "wsl")))
            XCTAssertTrue(life.cacheT3ThreadDetail(snapshot("C")))
            XCTAssertTrue(life.cacheT3ThreadDetail(snapshot("C", stopped: true)))
            XCTAssertFalse(life.cacheT3ThreadDetail(snapshot("A")))
            for index in 1...20 {
                var other = snapshot("A")
                other.meta.threadId = "other-\(index)"
                XCTAssertTrue(life.cacheT3ThreadDetail(other))
            }
            XCTAssertNil(life.cachedT3ThreadDetail(threadId: "same", environmentId: "mac"))
            XCTAssertTrue(life.cacheT3ThreadDetail(snapshot("A")))
        }
    }
}

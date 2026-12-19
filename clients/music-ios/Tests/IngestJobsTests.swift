import Foundation
import XCTest
@testable import Yinqi

@MainActor
final class IngestJobsTests: XCTestCase {
    private func job(ref: String?, status: String, libraryId: String? = nil) throws -> IngestJob {
        var json = #"{"id":"j1","title":"夜に駆ける","artist":"YOASOBI","status":"\#(status)""#
        if let ref { json += #","ref":"\#(ref)""# }
        if let libraryId { json += #","libraryId":"\#(libraryId)""# }
        json += "}"
        return try JSONDecoder().decode(IngestJob.self, from: Data(json.utf8))
    }

    func testIngestJobDecodesRefAndResolvedRefFallsBackToKey() throws {
        let withRef = try job(ref: "netease:1949", status: "queued")
        XCTAssertEqual(withRef.ref, "netease:1949")
        XCTAssertEqual(withRef.resolvedRef, "netease:1949")

        let keyOnly = try JSONDecoder().decode(IngestJob.self, from: Data(#"{"id":"j2","key":"qq:88","title":"t","artist":"a","status":"queued"}"#.utf8))
        XCTAssertNil(keyOnly.ref)
        XCTAssertEqual(keyOnly.resolvedRef, "qq:88")
    }

    func testActiveJobEvidenceRestoresSubmittedMarkAcrossRelaunch() throws {
        let jobs = [try job(ref: "netease:1949", status: "processing")]
        let result = YinqiStore.reconciledIngestedSongIDs(current: [], jobs: jobs)
        XCTAssertTrue(result.contains("online:netease:1949"))
    }

    func testFailedJobDropsSubmittedMark() throws {
        let jobs = [try job(ref: "netease:1949", status: "failed")]
        let result = YinqiStore.reconciledIngestedSongIDs(current: ["online:netease:1949"], jobs: jobs)
        XCTAssertFalse(result.contains("online:netease:1949"))
    }

    func testCompletedJobDropsSubmittedMark() throws {
        let jobs = [try job(ref: "netease:1949", status: "complete", libraryId: "lib-1")]
        let result = YinqiStore.reconciledIngestedSongIDs(current: ["online:netease:1949"], jobs: jobs)
        XCTAssertFalse(result.contains("online:netease:1949"))
    }

    func testActiveResubmissionWinsOverStaleFailure() throws {
        let failed = try job(ref: "netease:1949", status: "failed")
        let active = try job(ref: "netease:1949", status: "queued")
        // 去重后只剩最新的活跃任务时
        let deduped = YinqiStore.dedupeIngestJobs([active, failed])
        XCTAssertEqual(deduped.count, 1)
        XCTAssertEqual(deduped.first?.status, "queued")
        let result = YinqiStore.reconciledIngestedSongIDs(current: [], jobs: deduped)
        XCTAssertTrue(result.contains("online:netease:1949"))
        // 即使两条都在（未去重），活跃也优先于失败
        let both = YinqiStore.reconciledIngestedSongIDs(current: [], jobs: [active, failed])
        XCTAssertTrue(both.contains("online:netease:1949"))
    }

    func testSongsWithoutJobEvidenceKeepTheirMark() throws {
        let jobs = [try job(ref: "netease:9999", status: "failed")]
        let result = YinqiStore.reconciledIngestedSongIDs(current: ["online:netease:1949"], jobs: jobs)
        XCTAssertTrue(result.contains("online:netease:1949"), "任务窗口外的旧提交无法证伪，保持原样")
    }

    func testDedupeKeepsFirstOccurrencePerRef() throws {
        let a = try job(ref: "netease:1", status: "complete")
        let b = try job(ref: "netease:1", status: "failed")
        let c = try job(ref: "netease:2", status: "queued")
        let deduped = YinqiStore.dedupeIngestJobs([a, b, c])
        XCTAssertEqual(deduped.count, 2)
        XCTAssertTrue(deduped[0].isComplete)
    }
}

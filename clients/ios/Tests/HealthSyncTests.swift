import XCTest
@testable import Hibi

final class HealthSyncTests: XCTestCase {
    private func point(_ id: String) -> HealthPoint {
        HealthPoint(kind: .steps, start: Date(timeIntervalSince1970: 0), end: Date(timeIntervalSince1970: 60), value: 1, uuid: id, source: "t")
    }

    /// 回归：原来某一类查不出来（没授权）整轮就停，排在它后面的类永远轮不到；并支持 deletedObjects 墓碑单独推送。
    func testOneKindFailingDoesNotStopTheKindsAfterIt() async throws {
        struct NotAuthorized: Error {}
        var pushed: [String] = []
        var pushedDeleted: [String] = []
        var committed: [String] = []
        var failed: [String] = []
        let total = try await HealthSync.syncEach(["步数", "心率变异性", "血氧", "睡眠"],
            nextPage: { kind in
                if kind == "心率变异性" { throw NotAuthorized() }
                if kind == "睡眠" { return ([], ["del-sl-1"], { committed.append(kind) }, false) }
                return ([self.point(kind)], [], { committed.append(kind) }, false)
            },
            push: { points, deleted in
                pushed.append(contentsOf: points.map(\.uuid))
                pushedDeleted.append(contentsOf: deleted)
            },
            fetchFailed: { kind, _ in failed.append(kind) })
        XCTAssertEqual(total, 3)
        XCTAssertEqual(pushed, ["步数", "血氧"])
        XCTAssertEqual(pushedDeleted, ["del-sl-1"])
        XCTAssertEqual(committed, ["步数", "血氧", "睡眠"])
        XCTAssertEqual(failed, ["心率变异性"])
        XCTAssertEqual(HealthSync.backgroundImmediateTypes.count, 11, "后台 immediate 唤醒覆盖核心生理 11 类（含睡眠/心率/HRV/血氧/呼吸/训练与异常预警）")
        XCTAssertTrue(HealthSync.isUrgent(HealthSync.sampleType(.sleep)))
        XCTAssertTrue(HealthSync.isUrgent(HealthSync.sampleType(.workout)))
        XCTAssertTrue(HealthSync.isUrgent(HealthSync.sampleType(.alertHighHeartRate)))
        XCTAssertFalse(HealthSync.isUrgent(HealthSync.sampleType(.heartRate)))
        XCTAssertEqual(Set(HealthSync.kinds(for: HealthSync.sampleType(.sleep))), Set([.sleep, .inBed]))
    }

    func testPushFailureStopsTheRoundAndDoesNotAdvanceProgress() async {
        struct Offline: Error {}
        var committed: [String] = []
        var asked: [String] = []
        do {
            _ = try await HealthSync.syncEach(["步数", "心率"],
                nextPage: { kind in
                    asked.append(kind)
                    return ([self.point(kind)], [], { committed.append(kind) }, false)
                },
                push: { _, _ in throw Offline() },
                fetchFailed: { _, _ in XCTFail("推不上去不算查失败") })
            XCTFail("应该把网络错误抛出来")
        } catch {}
        XCTAssertEqual(asked, ["步数"])        // 网络不通，后面的类不白查
        XCTAssertTrue(committed.isEmpty)       // 没推上去，进度不动，下次从原处重来
    }

    func testPagesAreFollowedUntilTheLastOne() async throws {
        var page = 0
        var pushed = 0
        let total = try await HealthSync.syncEach(["心率"],
            nextPage: { _ in
                page += 1
                return ([self.point("p\(page)")], [], {}, page < 3)
            },
            push: { points, _ in pushed += points.count },
            fetchFailed: { _, _ in })
        XCTAssertEqual(total, 3)
        XCTAssertEqual(pushed, 3)
    }

    /// 2026-12-03 用户决定提速：同类型普通生理指标冷却 3 分钟（180s），睡眠/运动/心率异常预警绕过冷却立即推。
    func testBackgroundWakeUsesThreeMinuteCooldown() {
        let last = Date(timeIntervalSince1970: 1_000_000)
        XCTAssertEqual(HealthSync.minInterval, 180)
        XCTAssertNil(HealthBackground.waitBeforeSync(lastRun: nil, now: last))                              // 从没同步过：马上
        XCTAssertEqual(HealthBackground.waitBeforeSync(lastRun: last, now: last.addingTimeInterval(60)), 120)    // 才过 1 分钟：再等 2 分钟
        XCTAssertNil(HealthBackground.waitBeforeSync(lastRun: last, now: last.addingTimeInterval(180)))     // 满 3 分钟：马上
        XCTAssertNil(HealthBackground.waitBeforeSync(lastRun: last, now: last.addingTimeInterval(-60)))     // 时钟往回拨过：不卡住
    }

    func testStatusSentenceSaysWhatHappenedWithoutAnyHealthValues() {
        let tokyo = TimeZone(identifier: "Asia/Tokyo")!
        let at = ISO8601DateFormatter().date(from: "2026-11-12T15:20:00Z")!
        XCTAssertEqual(HealthStatus.describe(lastRun: nil, pushed: 0, errors: [:], authError: nil, background: nil, tz: tokyo), "还没同步过")
        let text = HealthStatus.describe(lastRun: at, pushed: 12, errors: ["heart_rate_variability": "x", "oxygen_saturation": "y", "推送": "断网"],
                                         authError: nil, background: "32 类都登记上了", tz: tokyo)
        XCTAssertEqual(text, "上次同步 11 月 13 日 00:20，推了 12 条；推送失败：断网；2 类没读到（多半是健康授权里没打开）；后台同步：32 类都登记上了")
    }
}

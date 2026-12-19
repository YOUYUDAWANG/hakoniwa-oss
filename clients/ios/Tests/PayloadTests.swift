import XCTest
@testable import Hibi

final class PayloadTests: XCTestCase {
    let tokyo = TimeZone(identifier: "Asia/Tokyo")!

    private func date(_ iso: String) -> Date { ISO8601DateFormatter().date(from: iso)! }

    func testLocalDayAndOffset() {
        // 东京时间 11 月 7 日凌晨 1:30，UTC 还在 6 日
        let d = date("2026-11-06T16:30:00Z")
        XCTAssertEqual(TimeFmt.day(d, tz: tokyo), "2026-11-07")
        XCTAssertEqual(TimeFmt.iso(d, tz: tokyo), "2026-11-07T01:30:00+09:00")
    }

    func testSleepCountsToWakeDayInHours() {
        let p = HealthPoint(kind: .sleep, start: date("2026-11-06T14:00:00Z"), end: date("2026-11-06T21:30:00Z"),
                            value: 0, uuid: "u1", source: "Apple Watch", note: "深睡")
        let m = HealthPayload.metric(p, tz: tokyo)
        XCTAssertEqual(m.kind, "sleep_analysis")
        XCTAssertEqual(m.value, 7.5)
        XCTAssertEqual(m.on_date, "2026-11-07")   // 23:00 睡、6:30 醒，算 7 日
        XCTAssertEqual(m.measured_at, "2026-11-06T23:00:00+09:00")
        XCTAssertEqual(m.mode, "delta")
        XCTAssertEqual(m.note, "深睡 | sleep_window:2026-11-06T23:00:00+09:00..2026-11-07T06:30:00+09:00")

        let bed = HealthPoint(kind: .inBed, start: date("2026-11-06T13:45:00Z"), end: date("2026-11-06T21:45:00Z"),
                              value: 0, uuid: "u2", source: "iPhone", note: "卧床")
        let bm = HealthPayload.metric(bed, tz: tokyo)
        XCTAssertEqual(bm.kind, "in_bed")
        XCTAssertEqual(bm.value, 8.0)
        XCTAssertEqual(bm.on_date, "2026-11-07")
        XCTAssertEqual(bm.note, "卧床 | sleep_window:2026-11-06T22:45:00+09:00..2026-11-07T06:45:00+09:00")
    }

    func testStepsAreDeltasHeartRateIsPoint() {
        let t = date("2026-11-07T00:00:00Z")
        XCTAssertEqual(HealthPayload.metric(HealthPoint(kind: .steps, start: t, end: t, value: 120, uuid: "a", source: "s"), tz: tokyo).mode, "delta")
        let hr = HealthPayload.metric(HealthPoint(kind: .heartRate, start: t, end: t, value: 72, uuid: "b", source: "s"), tz: tokyo)
        XCTAssertEqual(hr.mode, "point")
        XCTAssertEqual(hr.unit, "bpm")
        XCTAssertEqual(hr.id, "b")
    }

    func testWiderHealthKindsCarryUnitModeAndNote() {
        let t = date("2026-11-10T10:00:00Z")
        XCTAssertEqual(HealthKind.allCases.count, 54)
        XCTAssertEqual(Set(HealthKind.allCases.map(\.rawValue)).count, 54, "种类名不能重复，锚点按它存")
        XCTAssertEqual(HealthSync.uniqueSampleTypes.count, 53, "sleep 与 inBed 共用 sleepAnalysis 授权与后台监听")
        XCTAssertEqual(HealthSync.anchorKey(.sleep), "health.anchor.v2.sleep_analysis")
        XCTAssertEqual(HealthSync.anchorKey(.inBed), "health.anchor.in_bed")
        let run = HealthPayload.metric(HealthPoint(kind: .workout, start: t, end: t.addingTimeInterval(1920), value: 32, uuid: "w", source: "Apple Watch",
                                                   note: "跑步 · 280 kcal · 4.80 km"), tz: tokyo)
        XCTAssertEqual([run.kind, run.unit, run.mode, run.note ?? ""], ["workout", "分钟", "delta", "跑步 · 280 kcal · 4.80 km"])
        let hrv = HealthPayload.metric(HealthPoint(kind: .hrv, start: t, end: t, value: 48.5, uuid: "h", source: "s"), tz: tokyo)
        XCTAssertEqual([hrv.kind, hrv.unit, hrv.mode], ["heart_rate_variability", "ms", "point"])
        XCTAssertNil(hrv.note)
        XCTAssertEqual(HealthKind.distance.mode, "delta")
        XCTAssertEqual(HealthKind.standTime.mode, "delta")
        XCTAssertEqual(HealthKind.dietaryWater.mode, "delta")
        XCTAssertEqual(HealthKind.walkingSpeed.mode, "point")
        XCTAssertEqual(HealthKind.alertHighHeartRate.mode, "delta")
        XCTAssertEqual(HealthKind.alertSleepApnea.unit, "次")
        XCTAssertEqual(HealthKind.mood.mode, "point")
        XCTAssertFalse(String(data: try! JSONEncoder().encode(hrv), encoding: .utf8)!.contains("note"), "没有备注就不带这个字段")
        XCTAssertEqual([-0.9, -0.5, -0.2, 0, 0.3, 0.6, 0.9].map(HealthSync.valenceName), ["很不愉快", "不愉快", "略不愉快", "平静", "略愉快", "愉快", "很愉快"])
        XCTAssertEqual(HealthSync.workoutName(.running), "跑步")
        for k in HealthKind.allCases where !k.isCategorySample && ![.workout, .mood].contains(k) {
            XCTAssertNotNil(HealthSync.hkUnit(k), "\(k.rawValue) 是数量类，要有取数单位")
        }
    }

    func testWhichSegmentsGetUploaded() {
        let t = Date()
        var s = Segment(id: "x", device: .watch, startedAt: t, endedAt: t.addingTimeInterval(600), fileName: "x.m4a")
        XCTAssertTrue(s.needsVAD, "新录完且未标重点的段先走本机离线 VAD")
        XCTAssertFalse(s.needsUpload, "还没过 VAD 的段暂不上传")

        // VAD 判纯静音 -> 不上传
        s.vadChecked = true
        s.filteredOut = true
        XCTAssertTrue(s.isSilent)
        XCTAssertFalse(s.needsUpload, "纯静音段本地滤除不上传")

        // 纯静音但用户打了重点星标 -> 强制保留上传
        s.flagged = true
        XCTAssertFalse(s.isSilent)
        XCTAssertTrue(s.needsUpload, "打了重点标记的段强制保留上传")

        // 检出有效人声 -> 待上传，上传成功后追平 uploadedVersion
        s.flagged = false
        s.filteredOut = false
        s.speechSeconds = 18.5
        s.version = 2
        XCTAssertTrue(s.needsUpload)
        s.uploadedVersion = 2
        XCTAssertTrue(s.uploaded)
        XCTAssertFalse(s.needsUpload, "已上传过的版本不再重传")

        // 事后补打星标 -> 版本递增触发重推更新元数据
        s.flagged = true
        s.version = 3
        XCTAssertTrue(s.needsUpload, "改了标记要再同步一次")

        // 原音过期清理后不再上传
        s.uploadedVersion = 3
        s.audioDeleted = true
        XCTAssertFalse(s.needsUpload)
    }

    func testDayLogJSONShape() throws {
        let t = date("2026-11-07T01:00:00Z")
        var s = Segment(id: "watch-1", device: .watch, startedAt: t, endedAt: t.addingTimeInterval(300), fileName: "f", flagged: true, lang: "zh-CN")
        s.transcript = "聊了新店"
        let v = Visit(id: "visit-1", arrivedAt: t, departedAt: nil, name: "咖啡店", area: "东京都 渋谷区")
        let body = DayLogBody(recordings: [DayLog.recording(s, tz: tokyo)], visits: [DayLog.visit(v, tz: tokyo)])
        let json = try JSONSerialization.jsonObject(with: JSONEncoder().encode(body)) as! [String: Any]
        let rec = (json["recordings"] as! [[String: Any]])[0]
        XCTAssertEqual(rec["device"] as? String, "手表")
        XCTAssertEqual(rec["started_at"] as? String, "2026-11-07T10:00:00+09:00")
        XCTAssertEqual(rec["ended_at"] as? String, "2026-11-07T10:05:00+09:00")
        XCTAssertEqual(rec["on_date"] as? String, "2026-11-07")
        XCTAssertEqual(rec["flagged"] as? Bool, true)
        let visit = (json["visits"] as! [[String: Any]])[0]
        XCTAssertNil(visit["departed_at"] as? String, "还没离开就不带离开时间")
        XCTAssertEqual(visit["name"] as? String, "咖啡店")
    }

    func testBatches() {
        XCTAssertEqual(DayLog.batches(Array(0..<5), size: 2), [[0, 1], [2, 3], [4]])
        XCTAssertEqual(DayLog.batches([Int](), size: 2), [])
    }

    @MainActor
    func testVisitUpdateKeepsNameAndBumpsVersion() throws {
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        let store = Store(root: dir)
        let t = Date()
        store.upsert(visit: Visit(id: "v", arrivedAt: t, departedAt: nil, name: "咖啡店", area: "渋谷区"))
        store.markUploaded(segments: [:], visits: ["v": 1])
        XCTAssertFalse(store.visits[0].needsUpload)
        // 后来系统报「走了」，反查地名失败
        store.upsert(visit: Visit(id: "v", arrivedAt: t, departedAt: t.addingTimeInterval(600), name: "", area: ""))
        XCTAssertEqual(store.visits.count, 1)
        XCTAssertEqual(store.visits[0].name, "咖啡店")
        XCTAssertNotNil(store.visits[0].departedAt)
        XCTAssertTrue(store.visits[0].needsUpload)
        // 重新打开还在
        XCTAssertEqual(Store(root: dir).visits.first?.name, "咖啡店")
    }
}

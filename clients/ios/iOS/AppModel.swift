import AVFoundation
import BackgroundTasks
import CoreLocation
import EventKit
import Foundation
import Photos
import SwiftUI

struct SensoryQueueSnapshot: Equatable {
    var routePending: Int = 0
    var deviceSignalPending: Int = 0
    var appSwitchPending: Int = 0
    var applePayPending: Int = 0
    var shortcutEverRecorded: Bool = false
    var networkState: String = "wifi"
}

struct TodayVoiceOverview: Equatable {
    var totalSegments: Int
    var watchSegments: Int
    var phoneSegments: Int
    var filteredSilence: Int
    var archivedToDrive: Int
    var gdriveWritable: Bool?
}

/// 把录音（离线 VAD + 原音直传）、健康、地点、相册、日历与设备信号推送串起来。
@MainActor
final class AppModel: ObservableObject {
    static let shared = AppModel()
    static let bgTask = "org.hakoniwa.hibi.sync"

    let store: Store
    let recorder: PhoneRecorder
    let watch: WatchReceiver
    private let health = HealthSync.shared
    private let places = PlaceLogger()

    @Published var lastSync: Date?
    @Published var lastError: String?
    @Published private(set) var busy = false
    @Published private(set) var sensoryQueues = SensoryQueueSnapshot()
    @Published private(set) var voiceStatus: VoiceConnectorStatus?
    @Published private(set) var permissionRevision = 0

    @AppStorage("server") var server: String = (Bundle.main.object(forInfoDictionaryKey: "HibiServer") as? String) ?? "https://hakoniwa.example.com" {
        didSet { mirrorSharedCredentials() }
    }
    @AppStorage("keepAudioDays") var keepAudioDays: Int = 7
    @AppStorage("voiceUploadWifiOnly") var voiceUploadWifiOnly: Bool = true
    @AppStorage("healthOn") var healthOn: Bool = true {
        didSet { applySensorSwitches() }
    }
    @AppStorage("placesOn") var placesOn: Bool = true {
        didSet { applySensorSwitches() }
    }
    @AppStorage("photosOn") var photosOn: Bool = true {
        didSet { applySensorSwitches() }
    }
    @AppStorage("calendarOn") var calendarOn: Bool = true {
        didSet { applySensorSwitches() }
    }

    func applySensorSwitches() {
        if healthOn && HealthSync.available {
            HealthBackground.shared.start()
        } else {
            HealthBackground.shared.stop()
        }
        if placesOn {
            places.start()
            RouteLogger.shared.start()
        } else {
            places.stop()
            RouteLogger.shared.stop()
        }
        if photosOn {
            PhotoSync.shared.registerObserverIfAuthorized()
        } else {
            PhotoSync.shared.unregisterObserver()
        }
        if calendarOn && CalendarSyncStatus.hasAnyAccess {
            CalendarReminderSync.shared.startObserving()
        } else {
            CalendarReminderSync.shared.stopObserving()
        }
        permissionRevision += 1
    }

    var apiKey: String {
        get { Keychain.get("apiKey") ?? "" }
        set {
            Keychain.set(newValue.trimmingCharacters(in: .whitespacesAndNewlines), for: "apiKey")
            mirrorSharedCredentials()
            objectWillChange.send()
        }
    }

    init() {
        store = Store()
        recorder = PhoneRecorder(dir: store.recordingsDir)
        watch = WatchReceiver(dir: store.recordingsDir)
        // 开发版把 key 写在 Secrets.xcconfig 里，第一次打开时放进钥匙串
        if Keychain.get("apiKey") == nil, let k = Bundle.main.object(forInfoDictionaryKey: "HibiAPIKey") as? String, !k.isEmpty {
            Keychain.set(k, for: "apiKey")
        }
        mirrorSharedCredentials()
        recorder.onSegment = { [weak self] s in self?.received(s) }
        watch.onSegment = { [weak self] s in self?.received(s) }
        watch.onBookmark = { [weak self] bmId, recordedAt, segId, offsetSec in
            Task { @MainActor [weak self] in
                await self?.relayWatchBookmark(id: bmId, recordedAt: recordedAt, segmentId: segId, offsetSec: offsetSec)
            }
        }
        watch.onEnergyAnchor = { _, recordedAt in
            Task { @MainActor in
                await ADHDSessionStore.shared.recordEnergyAnchor(source: "watch", at: recordedAt)
            }
        }
        places.onVisit = { [weak self] v in
            self?.store.upsert(visit: v)
            Task { await self?.process() }
        }
        // 应用正好活着时（比如在录音）看到手机锁上了：记一条，箱庭就知道这时候没人在用 App 了。
        NotificationCenter.default.addObserver(forName: UIApplication.protectedDataWillBecomeUnavailableNotification, object: nil, queue: nil) { _ in
            Task { await AppSwitchLog.shared.record(app: "", action: .locked) }
        }
    }

    func mirrorSharedCredentials() {
        SharedSpaceBridge.shared.saveCredentials(
            server: server,
            apiKey: Keychain.get("apiKey") ?? "",
            sessionToken: Keychain.get("hk_session")
        )
        watch.pushDirectCredentialsIfAvailable()
    }

    func launch() async {
        watch.activate()
        if healthOn && HealthSync.available {
            try? await health.requestAuth()       // 失败原因 HealthSync 自己会记下
            HealthBackground.shared.start()       // 授权页走完以后重新登记后台叫醒：没授权时登记的不生效
        }
        if placesOn {
            places.start()
            RouteLogger.shared.start()
        }
        if photosOn {
            PhotoSync.shared.registerObserverIfAuthorized()
        }
        if calendarOn && CalendarSyncStatus.hasAnyAccess {
            CalendarReminderSync.shared.startObserving()
        }
        DeviceSignalLogger.shared.onBecameWiFi = { [weak self] in
            Task { @MainActor [weak self] in
                await self?.process()
            }
        }
        DeviceSignalLogger.shared.start()
        ChargingFlushAndGeofence.shared.onChargingWiFiFlushNeeded = { [weak self] in
            Task { @MainActor [weak self] in
                await self?.process(forceSensors: true)
            }
        }
        ChargingFlushAndGeofence.shared.onGeofenceTransition = { [weak self] placeName, entered in
            // 不往 place_visits 伪造「到达 家 / 离开 家」停留行，改发干净的围栏进出信号，并联动 RouteLogger 与箱庭离家/离研究室提醒
            RouteLogger.shared.handleGeofenceTransition(placeName: placeName, entered: entered)
            Task { @MainActor [weak self] in
                await DeviceSignalStore.shared.record(
                    kind: "geofence_transition",
                    state: entered ? "enter" : "exit",
                    detail: placeName
                )
                await self?.process()
                await HakoniwaModel.shared.handleGeofenceTransition(placeName: placeName, entered: entered)
            }
        }
        ChargingFlushAndGeofence.shared.start()
        scheduleBackground()
        await process()
    }

    private func received(_ s: Segment) {
        store.add(s)
        Task { await process() }
    }

    private func relayWatchBookmark(id: String, recordedAt: Date, segmentId: String, offsetSec: Double) async {
        guard let api = try? APIClient(server: server, key: apiKey) else { return }
        struct BookmarkPayload: Encodable {
            let id: String
            let recorded_at: String
            let segment_id: String
            let offset_sec: Double
        }
        struct BookmarkIngest: Encodable {
            let source: String
            let kind: String
            let urgency: String
            let external_id: String
            let payload: BookmarkPayload
        }
        let body = BookmarkIngest(
            source: "iphone",
            kind: "watch_bookmark",
            urgency: "quiet",
            external_id: "wbm:\(id)",
            payload: .init(
                id: id,
                recorded_at: TimeFmt.iso(recordedAt),
                segment_id: segmentId,
                offset_sec: offsetSec
            )
        )
        _ = try? await api.post("api/ingest", body)
    }

    private var pendingResync = false
    private var pendingForceSensors = false

    /// 离线 VAD 滤静音 + 原音直传 + 全感官同步。录音切段与后台任务都会叫它。
    /// 若上一轮仍在跑，记下脏标记待本轮结束后自动补跑一次，不再静默丢弃强刷或新录音段。
    func process(forceSensors: Bool = false) async {
        if busy {
            pendingResync = true
            if forceSensors { pendingForceSensors = true }
            return
        }
        busy = true
        var runForce = forceSensors
        while true {
            pendingResync = false
            pendingForceSensors = false
            await sync(forceSensors: runForce)
            store.pruneAudio(keepDays: keepAudioDays)
            await refreshSensoryQueues()
            if pendingResync {
                runForce = pendingForceSensors
                continue
            }
            break
        }
        busy = false
    }

    func sync(forceSensors: Bool = false) async {
        mirrorSharedCredentials()
        let api = try? APIClient(server: server, key: apiKey)

        // 先跑语音流水线：离线 VAD 始终运行；24h 录音开启「仅 Wi-Fi 上传」时外出先安全暂存在手机，连回 Wi-Fi 自动补传
        let netState = DeviceSignalLogger.shared.currentNetworkState
        let allowVoiceUpload = !voiceUploadWifiOnly || netState == "wifi" || netState == "wired"
        var voiceError: Error?
        do {
            try await VoiceAudioUploader.processPending(store: store, api: api, allowUpload: allowVoiceUpload)
        } catch {
            voiceError = error
        }

        guard let api else {
            lastError = (voiceError ?? APIError.notConfigured).localizedDescription
            return
        }

        if let remoteVoice = await VoiceAudioUploader.fetchStatus(api: api) {
            voiceStatus = remoteVoice
        }

        var firstError: Error? = voiceError

        if placesOn {
            do {
                let visits = store.visits.filter(\.needsUpload)
                for batch in DayLog.batches(visits.map { ($0.id, $0.version, DayLog.visit($0)) }) {
                    try await api.post("api/connectors/day-log", DayLogBody(recordings: [], visits: batch.map(\.2)))
                    store.markUploaded(segments: [:], visits: Dictionary(uniqueKeysWithValues: batch.map { ($0.0, $0.1) }))
                }
            } catch {
                if firstError == nil { firstError = error }
            }
        }

        if healthOn && HealthSync.available {
            do {
                _ = try await health.sync(api: api)
            } catch {
                if firstError == nil { firstError = error }
            }
        }

        await AppSwitchLog.shared.flush()
        await DeviceSignalStore.shared.flush()
        await ApplePayLog.shared.flush()
        if placesOn {
            await RouteLogger.shared.flush()
        }
        if photosOn && PhotoSyncStatus.isAuthorized {
            _ = await PhotoSync.shared.sync(api: api, force: forceSensors)
            await ReceiptWhiteboardOCR.shared.scanRecentIfEligible(api: api)
        }
        if calendarOn && CalendarSyncStatus.hasAnyAccess {
            await CalendarReminderSync.shared.sync(api: api)
        }

        if let firstError {
            lastError = firstError.localizedDescription
        } else {
            lastSync = Date()
            lastError = nil
        }
    }

    func refreshVoiceStatus() async {
        guard let api = try? APIClient(server: server, key: apiKey) else { return }
        if let remote = await VoiceAudioUploader.fetchStatus(api: api) {
            voiceStatus = remote
        }
    }

    func refreshSensoryQueues() async {
        let devPending = await DeviceSignalStore.shared.pending.count
        let appPending = await AppSwitchLog.shared.pending.count
        let payPending = await ApplePayLog.shared.pending.count
        let routeCnt = RouteLogger.shared.pendingCount
        let hasLastAppSwitch = await AppSwitchLog.shared.lastSent != nil
        let everRecorded = UserDefaults.standard.bool(forKey: "shortcut.everRecorded")
            || appPending > 0
            || payPending > 0
            || hasLastAppSwitch
        sensoryQueues = SensoryQueueSnapshot(
            routePending: routeCnt,
            deviceSignalPending: devPending,
            appSwitchPending: appPending,
            applePayPending: payPending,
            shortcutEverRecorded: everRecorded,
            networkState: DeviceSignalLogger.shared.currentNetworkState
        )
    }

    /// 融合后端 `voice-status` 与手机本地今日统计，离线与在线都准确显示
    var todayVoiceOverview: TodayVoiceOverview {
        let cal = Calendar.current
        let now = Date()
        let todayActiveSegs = store.segments.filter { cal.isDate($0.startedAt, inSameDayAs: now) && !$0.isSilent }
        let localWatch = todayActiveSegs.filter { $0.device == .watch }.count
        let localPhone = todayActiveSegs.filter { $0.device == .phone }.count
        let localArchived = todayActiveSegs.filter(\.archivedToDrive).count
        let localFiltered = store.filteredSilenceCount(on: now)

        let watchCnt = max(voiceStatus?.todayWatch ?? 0, localWatch)
        let phoneCnt = max(voiceStatus?.todayPhone ?? 0, localPhone)
        let totalCnt = max(voiceStatus?.todayTotal ?? 0, watchCnt + phoneCnt)
        let filteredCnt = max(voiceStatus?.todayFiltered ?? 0, localFiltered)
        let archivedCnt = max(voiceStatus?.todayArchived ?? 0, localArchived)

        return TodayVoiceOverview(
            totalSegments: totalCnt,
            watchSegments: watchCnt,
            phoneSegments: phoneCnt,
            filteredSilence: filteredCnt,
            archivedToDrive: archivedCnt,
            gdriveWritable: voiceStatus?.gdriveWritable
        )
    }

    // MARK: - 感官一键授权与告警判断

    func authorizeHealth() async {
        healthOn = true
        guard HealthSync.available else { return }
        try? await health.requestAuth()
        HealthBackground.shared.start()
        permissionRevision += 1
        await process(forceSensors: true)
    }

    func authorizeLocation() {
        placesOn = true
        places.start()
        RouteLogger.shared.start()
        permissionRevision += 1
    }

    func authorizePhotos() async {
        photosOn = true
        _ = await PhotoSync.shared.requestAuthorization()
        permissionRevision += 1
        await process(forceSensors: true)
    }

    func authorizeCalendarAndReminders() async {
        calendarOn = true
        _ = await CalendarReminderSync.shared.requestAccess()
        permissionRevision += 1
        await process(forceSensors: true)
    }

    func authorizeMicrophone() async {
        _ = await AVAudioApplication.requestRecordPermission()
        permissionRevision += 1
    }

    /// 仅在真正出错或录音片段持续超过 3 小时未传出时才亮柔和提醒灯（正常排队不制造焦虑红点）
    var hasSensoryWarning: Bool {
        if lastError != nil { return true }
        if voiceStatus?.gdriveWritable == false { return true }
        let staleCutoff = Date().addingTimeInterval(-3 * 3600)
        if store.segments.contains(where: { ($0.needsUpload || $0.needsVAD) && $0.endedAt < staleCutoff }) {
            return true
        }
        if healthOn && (HealthStatus.errors["推送"] != nil || HealthStatus.authError != nil) {
            return true
        }
        if photosOn && PhotoSyncStatus.isAuthorized && PhotoSyncStatus.lastError != nil {
            return true
        }
        if calendarOn && CalendarSyncStatus.hasAnyAccess && CalendarSyncStatus.lastError != nil {
            return true
        }
        return false
    }

    func toggleFlag(_ s: Segment) {
        store.update(segment: s.id) {
            $0.flagged.toggle()
            if $0.flagged { $0.filteredOut = false }
            $0.version += 1
        }
        Task { await process() }
    }

    // MARK: 后台

    func scheduleBackground() {
        let req = BGAppRefreshTaskRequest(identifier: Self.bgTask)
        req.earliestBeginDate = Date().addingTimeInterval(15 * 60)
        try? BGTaskScheduler.shared.submit(req)
    }

    func handleBackground() async {
        scheduleBackground()
        await process()
    }

    // MARK: 队列与时间线

    var pendingVAD: Int { store.segments.filter(\.needsVAD).count }
    var segmentsPendingUpload: Int { store.segments.filter(\.needsUpload).count }
    var pendingUpload: Int { segmentsPendingUpload + store.visits.filter(\.needsUpload).count }

    enum Item: Identifiable {
        case seg(Segment), visit(Visit)
        var id: String { switch self { case let .seg(s): return s.id; case let .visit(v): return v.id } }
        var time: Date { switch self { case let .seg(s): return s.startedAt; case let .visit(v): return v.arrivedAt } }
    }

    func timeline(on day: Date) -> [Item] {
        let cal = Calendar.current
        let segs = store.segments.filter { cal.isDate($0.startedAt, inSameDayAs: day) }.map(Item.seg)
        let vs = store.visits.filter { cal.isDate($0.arrivedAt, inSameDayAs: day) }.map(Item.visit)
        return (segs + vs).sorted { $0.time > $1.time }
    }
}

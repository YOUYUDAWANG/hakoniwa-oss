import AVFoundation
import CoreLocation
import EventKit
import Foundation
import Photos

enum SensoryLamp: Equatable {
    case green
    case amber
    case off
}

enum SensoryActionKind: Equatable {
    case health
    case location
    case photos
    case calendar
    case microphone
    case openSettings
}

struct SensoryRowStatus: Identifiable, Equatable {
    var id: String
    var symbol: String
    var title: String
    var detail: String
    var lamp: SensoryLamp
    var actionTitle: String?
    var actionKind: SensoryActionKind?
}

@MainActor
enum SensoryEvaluator {
    static func shortTime(_ d: Date) -> String {
        let f = DateFormatter()
        f.locale = Locale(identifier: "zh_CN")
        f.dateFormat = Calendar.current.isDateInToday(d) ? "HH:mm" : "M/d HH:mm"
        return f.string(from: d)
    }

    static func evaluateRows(model: AppModel) -> [SensoryRowStatus] {
        let _ = model.permissionRevision
        return [
            healthRow(model: model),
            locationRow(model: model),
            deviceSignalRow(model: model),
            shortcutRow(model: model),
            photoRow(model: model),
            calendarRow(model: model),
        ]
    }

    static func audioSummary(
        model: AppModel,
        phoneRecording: Bool,
        watchRecording: Bool,
        watchPending: Int = 0
    ) -> (detail: String, lamp: SensoryLamp, micGranted: Bool, micDenied: Bool) {
        let _ = model.permissionRevision
        let micPerm = AVAudioApplication.shared.recordPermission
        let micOK = micPerm == .granted
        let pending = model.pendingVAD + model.segmentsPendingUpload + watchPending
        let recordingNow = phoneRecording || watchRecording
        let gdriveWarn = model.voiceStatus?.gdriveWritable == false
        let lamp: SensoryLamp = !micOK ? .off : ((pending > 0 || gdriveWarn) ? .amber : .green)
        let detail: String
        if !micOK {
            detail = micPerm == .denied ? "麦克风权限已关" : "还没允许用麦克风"
        } else {
            let modeWord: String = {
                if phoneRecording && watchRecording { return "手机和手表都在运行" }
                if watchRecording { return "手表在运行" }
                if phoneRecording { return "手机在运行" }
                return "没在运行"
            }()
            detail = pending > 0 ? "\(modeWord) · 还有 \(pending) 段没传完" : modeWord
        }
        return (detail, lamp, micOK, micPerm == .denied)
    }

    private static func healthRow(model: AppModel) -> SensoryRowStatus {
        let hasErr = HealthStatus.errors["推送"] != nil || HealthStatus.authError != nil
        let synced = HealthStatus.lastRun != nil
        let lamp: SensoryLamp = !model.healthOn ? .off : (hasErr ? .amber : (synced ? .green : .amber))
        let detail: String = {
            if !model.healthOn { return "已关闭" }
            if let err = HealthStatus.errors["推送"] ?? HealthStatus.authError { return "同步出错 · \(err.prefix(28))" }
            if let last = HealthStatus.lastRun { return "\(shortTime(last)) 同步了 \(HealthStatus.lastPushed) 条" }
            return "还没授权"
        }()
        let needsAction = !model.healthOn || !synced
        return SensoryRowStatus(
            id: "health", symbol: "heart.text.square", title: "健康数据", detail: detail, lamp: lamp,
            actionTitle: needsAction ? "开启" : nil, actionKind: needsAction ? .health : nil
        )
    }

    private static func locationRow(model: AppModel) -> SensoryRowStatus {
        let auth = CLLocationManager().authorizationStatus
        let totalQueue = model.store.visits.filter(\.needsUpload).count + model.sensoryQueues.routePending
        let lamp: SensoryLamp = {
            if !model.placesOn { return .off }
            switch auth {
            case .authorizedAlways: return totalQueue > 0 ? .amber : .green
            case .authorizedWhenInUse: return .amber
            default: return .off
            }
        }()
        let detail: String = {
            if !model.placesOn { return "已关闭" }
            let word: String
            switch auth {
            case .authorizedAlways: word = "始终允许"
            case .authorizedWhenInUse: word = "仅使用期间（建议改为始终）"
            case .denied, .restricted: word = "权限已关"
            default: word = "尚未授权"
            }
            return totalQueue > 0 ? "\(word) · 还有 \(totalQueue) 条没传" : word
        }()
        let denied = auth == .denied || auth == .restricted
        let needsReq = !model.placesOn || auth == .notDetermined || auth == .authorizedWhenInUse
        return SensoryRowStatus(
            id: "location", symbol: "location.north.line", title: "位置与足迹", detail: detail, lamp: lamp,
            actionTitle: denied ? "去设置" : (needsReq ? "开启" : nil),
            actionKind: denied ? .openSettings : (needsReq ? .location : nil)
        )
    }

    private static func deviceSignalRow(model: AppModel) -> SensoryRowStatus {
        let q = model.sensoryQueues.deviceSignalPending
        let net: String
        switch model.sensoryQueues.networkState {
        case "wifi": net = "Wi-Fi"
        case "cellular": net = "蜂窝网络"
        case "wired": net = "有线"
        case "offline": net = "离线"
        default: net = model.sensoryQueues.networkState
        }
        return SensoryRowStatus(
            id: "devsig", symbol: "antenna.radiowaves.left.and.right", title: "电量、耳机与网络",
            detail: q > 0 ? "现在是 \(net) · 还有 \(q) 条没传" : "现在是 \(net)",
            lamp: q > 0 ? .amber : .green
        )
    }

    private static func shortcutRow(model: AppModel) -> SensoryRowStatus {
        let q = model.sensoryQueues.appSwitchPending + model.sensoryQueues.applePayPending
        let connected = model.sensoryQueues.shortcutEverRecorded || q > 0
        if !connected {
            return SensoryRowStatus(
                id: "shortcut", symbol: "bolt.horizontal.circle", title: "App 切换与刷卡",
                detail: "未接入（尚未收到快捷指令事件）",
                lamp: .off
            )
        }
        return SensoryRowStatus(
            id: "shortcut", symbol: "bolt.horizontal.circle", title: "App 切换与刷卡",
            detail: q > 0 ? "还有 \(q) 条没传" : "正常",
            lamp: q > 0 ? .amber : .green
        )
    }

    private static func photoRow(model: AppModel) -> SensoryRowStatus {
        let auth = PhotoSyncStatus.authStatus
        let authorized = auth == .authorized || auth == .limited
        let err = PhotoSyncStatus.lastError
        let lamp: SensoryLamp = (!model.photosOn || !authorized) ? .off : (err != nil ? .amber : .green)
        let detail: String = {
            if !model.photosOn { return "已关闭" }
            if !authorized { return auth == .denied ? "相册权限已关" : "只传时间和地点，不传原图" }
            if let err { return "同步出错 · \(err.prefix(26))" }
            return "\(PhotoSyncStatus.lastSyncAt.map(shortTime) ?? "还没同步") · 共 \(PhotoSyncStatus.totalPushed) 张"
        }()
        let denied = auth == .denied || auth == .restricted
        let needsReq = !model.photosOn || auth == .notDetermined
        return SensoryRowStatus(
            id: "photos", symbol: "photo.on.rectangle.angled", title: "相册", detail: detail, lamp: lamp,
            actionTitle: denied ? "去设置" : (needsReq ? "开启" : nil),
            actionKind: denied ? .openSettings : (needsReq ? .photos : nil)
        )
    }

    private static func calendarRow(model: AppModel) -> SensoryRowStatus {
        let calOK = CalendarSyncStatus.hasCalendarFullAccess
        let remOK = CalendarSyncStatus.hasReminderFullAccess
        let err = CalendarSyncStatus.lastError
        let lamp: SensoryLamp = (!model.calendarOn || (!calOK && !remOK)) ? .off : ((!calOK || !remOK || err != nil) ? .amber : .green)
        let deniedAny = CalendarSyncStatus.calendarAuth == .denied || CalendarSyncStatus.reminderAuth == .denied
        let detail: String = {
            if !model.calendarOn { return "已关闭" }
            if !calOK && !remOK { return deniedAny ? "日历和提醒的权限已关" : "同步近期日程和没做完的提醒" }
            if let err { return "同步出错 · \(err.prefix(26))" }
            return "\(CalendarSyncStatus.lastSyncAt.map(shortTime) ?? "已开启") · 日程 \(CalendarSyncStatus.eventCount) · 提醒 \(CalendarSyncStatus.reminderCount)"
        }()
        let needsAction = !model.calendarOn || !calOK || !remOK
        return SensoryRowStatus(
            id: "calendar", symbol: "calendar", title: "日历与提醒事项", detail: detail, lamp: lamp,
            actionTitle: needsAction ? (deniedAny ? "去设置" : "开启") : nil,
            actionKind: needsAction ? (deniedAny ? .openSettings : .calendar) : nil
        )
    }
}

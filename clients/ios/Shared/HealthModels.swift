import Foundation

/// 时间格式：日期按本地时区算哪一天，时刻带时区偏移（「箱庭」那边要求带时区）。
enum TimeFmt {
    static func day(_ d: Date, tz: TimeZone = .current) -> String {
        var cal = Calendar(identifier: .gregorian)
        cal.timeZone = tz
        let c = cal.dateComponents([.year, .month, .day], from: d)
        return String(format: "%04d-%02d-%02d", c.year ?? 0, c.month ?? 0, c.day ?? 0)
    }

    static func iso(_ d: Date, tz: TimeZone = .current) -> String {
        let f = ISO8601DateFormatter()
        f.timeZone = tz
        f.formatOptions = [.withInternetDateTime]
        return f.string(from: d)
    }
}

// MARK: - 健康数据（iPhone 与 Apple Watch 共用的 POST /api/connectors/apple-health 协议）

enum HealthKind: String, CaseIterable, Codable, Sendable {
    case steps = "step_count"
    case exercise = "apple_exercise_time"
    case heartRate = "heart_rate"
    case restingHeartRate = "resting_heart_rate"
    case weight = "weight_body_mass"
    case sleep = "sleep_analysis"
    case hrv = "heart_rate_variability"
    case respiratoryRate = "respiratory_rate"
    case oxygen = "oxygen_saturation"
    case wristTemperature = "sleeping_wrist_temperature"
    case breathingDisturbances = "breathing_disturbances"
    case walkingHeartRate = "walking_heart_rate_average"
    case vo2Max = "vo2_max"
    case systolic = "blood_pressure_systolic"
    case diastolic = "blood_pressure_diastolic"
    case glucose = "blood_glucose"
    case bodyTemperature = "body_temperature"
    case distance = "walking_running_distance"
    case flights = "flights_climbed"
    case activeEnergy = "active_energy"
    case daylight = "time_in_daylight"
    case environmentalAudio = "environmental_audio_exposure"
    case headphoneAudio = "headphone_audio_exposure"
    case workout = "workout"
    case mood = "state_of_mind"
    case alertHighHeartRate = "alert_high_heart_rate"
    case alertLowHeartRate = "alert_low_heart_rate"
    case alertIrregularRhythm = "alert_irregular_rhythm"
    case alertSleepApnea = "alert_sleep_apnea"
    case alertLowCardioFitness = "alert_low_cardio_fitness"
    case alertEnvironmentalAudio = "alert_environmental_audio"
    case alertHeadphoneAudio = "alert_headphone_audio"
    case inBed = "in_bed"
    case standTime = "apple_stand_time"
    case standHour = "apple_stand_hour"
    case basalEnergy = "basal_energy"
    case handwashing = "handwashing"
    case toothbrushing = "toothbrushing"
    case mindfulMinutes = "mindful_minutes"
    case cyclingDistance = "cycling_distance"
    case walkingSpeed = "walking_speed"
    case walkingStepLength = "walking_step_length"
    case walkingDoubleSupport = "walking_double_support"
    case walkingAsymmetry = "walking_asymmetry"
    case stairAscentSpeed = "stair_ascent_speed"
    case stairDescentSpeed = "stair_descent_speed"
    case sixMinuteWalk = "six_minute_walk"
    case runningPower = "running_power"
    case runningSpeed = "running_speed"
    case bodyFatPercentage = "body_fat_percentage"
    case leanBodyMass = "lean_body_mass"
    case bmi = "bmi"
    case dietaryWater = "dietary_water"
    case dietaryCaffeine = "dietary_caffeine"

    /// 系统发过的健康提醒：一次提醒算一条
    var isAlert: Bool { rawValue.hasPrefix("alert_") }

    /// 类别/事件样本（不走 HKQuantitySample 单位换算）
    var isCategorySample: Bool {
        if isAlert { return true }
        switch self {
        case .sleep, .inBed, .standHour, .handwashing, .toothbrushing, .mindfulMinutes: return true
        default: return false
        }
    }

    /// 睡眠、体能训练、心率/节律异常预警等高时效事件：触发即刻推送，不走冷却节流。
    var isUrgentDelivery: Bool {
        if isAlert { return true }
        switch self {
        case .sleep, .inBed, .workout: return true
        default: return false
        }
    }

    var unit: String {
        switch self {
        case .steps: return "步"
        case .exercise, .daylight, .workout, .standTime, .mindfulMinutes: return "分钟"
        case .heartRate, .restingHeartRate, .walkingHeartRate: return "bpm"
        case .weight, .leanBodyMass: return "kg"
        case .sleep, .inBed, .standHour: return "小时"
        case .hrv: return "ms"
        case .respiratoryRate: return "次/分"
        case .oxygen, .walkingDoubleSupport, .walkingAsymmetry, .bodyFatPercentage: return "%"
        case .wristTemperature, .bodyTemperature: return "°C"
        case .breathingDisturbances: return "次/时"
        case .vo2Max: return "ml/kg·min"
        case .systolic, .diastolic: return "mmHg"
        case .glucose: return "mmol/L"
        case .distance, .cyclingDistance: return "km"
        case .flights: return "层"
        case .activeEnergy, .basalEnergy: return "kcal"
        case .environmentalAudio, .headphoneAudio: return "dB"
        case .mood: return "愉悦度"
        case .handwashing, .toothbrushing: return "秒"
        case .walkingSpeed, .runningSpeed: return "km/h"
        case .walkingStepLength: return "cm"
        case .stairAscentSpeed, .stairDescentSpeed: return "m/s"
        case .sixMinuteWalk: return "m"
        case .runningPower: return "W"
        case .bmi: return ""
        case .dietaryWater: return "mL"
        case .dietaryCaffeine: return "mg"
        default: return "次"
        }
    }

    /// 步数、运动、睡眠、距离、楼层、能量、日光、训练、提醒等是一段段的增量，「箱庭」按来源相加；别的是测量值
    var mode: String {
        switch self {
        case .steps, .exercise, .sleep, .inBed, .distance, .cyclingDistance, .flights,
             .activeEnergy, .basalEnergy, .daylight, .workout,
             .standTime, .standHour, .handwashing, .toothbrushing, .mindfulMinutes,
             .dietaryWater, .dietaryCaffeine:
            return "delta"
        default:
            return isAlert ? "delta" : "point"
        }
    }
}

/// 从 HealthKit 样本抽出来的一个点（不依赖 HealthKit，方便双端共享与单测）
struct HealthPoint: Equatable, Sendable {
    let kind: HealthKind
    let start: Date
    let end: Date
    let value: Double
    let uuid: String
    let source: String
    /// 训练的种类和消耗、心情的说法；「箱庭」那边加密存
    var note: String? = nil
}

struct HealthMetric: Encodable, Equatable, Sendable {
    let kind: String
    let value: Double
    let unit: String
    let on_date: String
    let measured_at: String
    let id: String
    let source: String
    let mode: String
    var note: String? = nil
}

struct HealthBody: Encodable, Sendable {
    let metrics: [HealthMetric]
    var deleted: [String]? = nil
}

enum HealthPayload {
    static func sleepWindowNote(start: Date, end: Date, existing: String?, tz: TimeZone = .current) -> String? {
        let base = (existing ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        guard end > start else { return base.isEmpty ? nil : base }
        if base.contains("sleep_window:") { return base }
        let win = "sleep_window:\(TimeFmt.iso(start, tz: tz))..\(TimeFmt.iso(end, tz: tz))"
        return base.isEmpty ? win : "\(base) | \(win)"
    }

    static func metric(_ p: HealthPoint, tz: TimeZone = .current) -> HealthMetric {
        if p.kind == .sleep || p.kind == .inBed {
            // 一段睡眠或卧床算进醒来那天，换成小时，并把起止时刻编码进备注供 24h 作息还原
            let hours = (p.end.timeIntervalSince(p.start) / 3600 * 1000).rounded() / 1000
            let note = sleepWindowNote(start: p.start, end: p.end, existing: p.note, tz: tz)
            return HealthMetric(kind: p.kind.rawValue, value: hours, unit: p.kind.unit, on_date: TimeFmt.day(p.end, tz: tz),
                                measured_at: TimeFmt.iso(p.start, tz: tz), id: p.uuid, source: p.source, mode: p.kind.mode, note: note)
        }
        return HealthMetric(kind: p.kind.rawValue, value: p.value, unit: p.kind.unit, on_date: TimeFmt.day(p.start, tz: tz),
                            measured_at: TimeFmt.iso(p.start, tz: tz), id: p.uuid, source: p.source, mode: p.kind.mode, note: p.note)
    }
}

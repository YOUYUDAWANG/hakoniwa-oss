#if canImport(HealthKit)
import Foundation
import HealthKit

/// iPhone 与 Apple Watch 共享的 HealthKit 类型映射与样本转换器，确保双端推送的样本 ID 与格式 100% 一致可去重。
enum HealthKitMapper {
    static func sampleType(_ kind: HealthKind) -> HKSampleType {
        switch kind {
        case .steps: return HKQuantityType(.stepCount)
        case .exercise: return HKQuantityType(.appleExerciseTime)
        case .heartRate: return HKQuantityType(.heartRate)
        case .restingHeartRate: return HKQuantityType(.restingHeartRate)
        case .weight: return HKQuantityType(.bodyMass)
        case .sleep, .inBed: return HKCategoryType(.sleepAnalysis)
        case .hrv: return HKQuantityType(.heartRateVariabilitySDNN)
        case .respiratoryRate: return HKQuantityType(.respiratoryRate)
        case .oxygen: return HKQuantityType(.oxygenSaturation)
        case .wristTemperature: return HKQuantityType(.appleSleepingWristTemperature)
        case .breathingDisturbances: return HKQuantityType(.appleSleepingBreathingDisturbances)
        case .walkingHeartRate: return HKQuantityType(.walkingHeartRateAverage)
        case .vo2Max: return HKQuantityType(.vo2Max)
        case .systolic: return HKQuantityType(.bloodPressureSystolic)
        case .diastolic: return HKQuantityType(.bloodPressureDiastolic)
        case .glucose: return HKQuantityType(.bloodGlucose)
        case .bodyTemperature: return HKQuantityType(.bodyTemperature)
        case .distance: return HKQuantityType(.distanceWalkingRunning)
        case .flights: return HKQuantityType(.flightsClimbed)
        case .activeEnergy: return HKQuantityType(.activeEnergyBurned)
        case .daylight: return HKQuantityType(.timeInDaylight)
        case .environmentalAudio: return HKQuantityType(.environmentalAudioExposure)
        case .headphoneAudio: return HKQuantityType(.headphoneAudioExposure)
        case .workout: return HKObjectType.workoutType()
        case .mood: return HKSampleType.stateOfMindType()
        case .alertHighHeartRate: return HKCategoryType(.highHeartRateEvent)
        case .alertLowHeartRate: return HKCategoryType(.lowHeartRateEvent)
        case .alertIrregularRhythm: return HKCategoryType(.irregularHeartRhythmEvent)
        case .alertSleepApnea: return HKCategoryType(.sleepApneaEvent)
        case .alertLowCardioFitness: return HKCategoryType(.lowCardioFitnessEvent)
        case .alertEnvironmentalAudio: return HKCategoryType(.environmentalAudioExposureEvent)
        case .alertHeadphoneAudio: return HKCategoryType(.headphoneAudioExposureEvent)
        case .standTime: return HKQuantityType(.appleStandTime)
        case .standHour: return HKCategoryType(.appleStandHour)
        case .basalEnergy: return HKQuantityType(.basalEnergyBurned)
        case .handwashing: return HKCategoryType(.handwashingEvent)
        case .toothbrushing: return HKCategoryType(.toothbrushingEvent)
        case .mindfulMinutes: return HKCategoryType(.mindfulSession)
        case .cyclingDistance: return HKQuantityType(.distanceCycling)
        case .walkingSpeed: return HKQuantityType(.walkingSpeed)
        case .walkingStepLength: return HKQuantityType(.walkingStepLength)
        case .walkingDoubleSupport: return HKQuantityType(.walkingDoubleSupportPercentage)
        case .walkingAsymmetry: return HKQuantityType(.walkingAsymmetryPercentage)
        case .stairAscentSpeed: return HKQuantityType(.stairAscentSpeed)
        case .stairDescentSpeed: return HKQuantityType(.stairDescentSpeed)
        case .sixMinuteWalk: return HKQuantityType(.sixMinuteWalkTestDistance)
        case .runningPower: return HKQuantityType(.runningPower)
        case .runningSpeed: return HKQuantityType(.runningSpeed)
        case .bodyFatPercentage: return HKQuantityType(.bodyFatPercentage)
        case .leanBodyMass: return HKQuantityType(.leanBodyMass)
        case .bmi: return HKQuantityType(.bodyMassIndex)
        case .dietaryWater: return HKQuantityType(.dietaryWater)
        case .dietaryCaffeine: return HKQuantityType(.dietaryCaffeine)
        }
    }

    static func hkUnit(_ kind: HealthKind) -> HKUnit? {
        switch kind {
        case .steps, .flights, .breathingDisturbances, .bmi: return .count()
        case .exercise, .daylight, .standTime: return .minute()
        case .heartRate, .restingHeartRate, .walkingHeartRate, .respiratoryRate: return .count().unitDivided(by: .minute())
        case .weight, .leanBodyMass: return .gramUnit(with: .kilo)
        case .hrv: return .secondUnit(with: .milli)
        case .oxygen, .walkingDoubleSupport, .walkingAsymmetry, .bodyFatPercentage: return .percent()
        case .wristTemperature, .bodyTemperature: return .degreeCelsius()
        case .vo2Max: return HKUnit(from: "ml/kg*min")
        case .systolic, .diastolic: return .millimeterOfMercury()
        case .glucose: return HKUnit.moleUnit(with: .milli, molarMass: HKUnitMolarMassBloodGlucose).unitDivided(by: .liter())
        case .distance, .cyclingDistance: return .meterUnit(with: .kilo)
        case .activeEnergy, .basalEnergy: return .kilocalorie()
        case .environmentalAudio, .headphoneAudio: return .decibelAWeightedSoundPressureLevel()
        case .walkingSpeed, .runningSpeed: return HKUnit.meterUnit(with: .kilo).unitDivided(by: .hour())
        case .walkingStepLength: return .meterUnit(with: .centi)
        case .stairAscentSpeed, .stairDescentSpeed: return HKUnit.meter().unitDivided(by: .second())
        case .sixMinuteWalk: return .meter()
        case .runningPower: return .watt()
        case .dietaryWater: return .literUnit(with: .milli)
        case .dietaryCaffeine: return .gramUnit(with: .milli)
        default: return nil
        }
    }

    static func isPercentKind(_ kind: HealthKind) -> Bool {
        switch kind {
        case .oxygen, .walkingDoubleSupport, .walkingAsymmetry, .bodyFatPercentage: return true
        default: return false
        }
    }

    static func kinds(for sampleType: HKSampleType, among pool: [HealthKind] = HealthKind.allCases) -> [HealthKind] {
        pool.filter { Self.sampleType($0) == sampleType }
    }

    static func isUrgent(_ sampleType: HKSampleType) -> Bool {
        kinds(for: sampleType).contains(where: \.isUrgentDelivery)
    }

    static func point(_ kind: HealthKind, _ s: HKSample) -> HealthPoint? {
        let src = s.sourceRevision.source.name
        if let w = s as? HKWorkout {
            guard kind == .workout else { return nil }
            var parts = [workoutName(w.workoutActivityType)]
            if let kcal = w.statistics(for: HKQuantityType(.activeEnergyBurned))?.sumQuantity()?.doubleValue(for: .kilocalorie()), kcal >= 1 {
                parts.append("\(Int(kcal.rounded())) kcal")
            }
            for id in [HKQuantityTypeIdentifier.distanceWalkingRunning, .distanceCycling, .distanceSwimming] {
                if let km = w.statistics(for: HKQuantityType(id))?.sumQuantity()?.doubleValue(for: .meterUnit(with: .kilo)), km >= 0.05 {
                    parts.append(String(format: "%.2f km", km))
                    break
                }
            }
            return HealthPoint(kind: kind, start: w.startDate, end: w.endDate, value: (w.duration / 60 * 10).rounded() / 10,
                               uuid: w.uuid.uuidString, source: src, note: parts.joined(separator: " · "))
        }
        if let m = s as? HKStateOfMind {
            guard kind == .mood else { return nil }
            let scope = m.kind == .dailyMood ? "全天心情" : "当下情绪"
            return HealthPoint(kind: kind, start: m.startDate, end: m.endDate, value: (m.valence * 100).rounded() / 100,
                               uuid: m.uuid.uuidString, source: src, note: "\(scope) · \(valenceName(m.valence))")
        }
        if let c = s as? HKCategorySample {
            if kind.isAlert {
                return HealthPoint(kind: kind, start: c.startDate, end: c.endDate, value: 1, uuid: c.uuid.uuidString, source: src)
            }
            switch kind {
            case .sleep:
                guard HKCategoryValueSleepAnalysis.allAsleepValues.map(\.rawValue).contains(c.value) else { return nil }
                return HealthPoint(kind: kind, start: c.startDate, end: c.endDate, value: 0,
                                   uuid: c.uuid.uuidString, source: src, note: sleepStageName(c.value))
            case .inBed:
                guard c.value == HKCategoryValueSleepAnalysis.inBed.rawValue else { return nil }
                return HealthPoint(kind: kind, start: c.startDate, end: c.endDate, value: 0,
                                   uuid: c.uuid.uuidString, source: src, note: "卧床")
            case .standHour:
                guard c.value == HKCategoryValueAppleStandHour.stood.rawValue else { return nil }
                return HealthPoint(kind: kind, start: c.startDate, end: c.endDate, value: 1, uuid: c.uuid.uuidString, source: src)
            case .handwashing, .toothbrushing:
                let secs = max(0, (c.endDate.timeIntervalSince(c.startDate) * 10).rounded() / 10)
                return HealthPoint(kind: kind, start: c.startDate, end: c.endDate, value: secs, uuid: c.uuid.uuidString, source: src)
            case .mindfulMinutes:
                let mins = max(0, (c.endDate.timeIntervalSince(c.startDate) / 60 * 100).rounded() / 100)
                return HealthPoint(kind: kind, start: c.startDate, end: c.endDate, value: mins, uuid: c.uuid.uuidString, source: src)
            default:
                return nil
            }
        }
        guard let q = s as? HKQuantitySample, let unit = hkUnit(kind), q.quantity.is(compatibleWith: unit) else { return nil }
        let raw = q.quantity.doubleValue(for: unit) * (isPercentKind(kind) ? 100 : 1)
        return HealthPoint(kind: kind, start: q.startDate, end: q.endDate, value: (raw * 100).rounded() / 100, uuid: q.uuid.uuidString, source: src)
    }

    static func sleepStageName(_ raw: Int) -> String {
        switch HKCategoryValueSleepAnalysis(rawValue: raw) {
        case .asleepDeep: return "深睡"
        case .asleepCore: return "核心睡眠"
        case .asleepREM: return "快速眼动"
        default: return "睡眠"
        }
    }

    static func valenceName(_ v: Double) -> String {
        switch v {
        case ..<(-0.71): return "很不愉快"
        case ..<(-0.43): return "不愉快"
        case ..<(-0.14): return "略不愉快"
        case ..<0.14: return "平静"
        case ..<0.43: return "略愉快"
        case ..<0.71: return "愉快"
        default: return "很愉快"
        }
    }

    static func workoutName(_ t: HKWorkoutActivityType) -> String {
        switch t {
        case .running: return "跑步"
        case .walking: return "步行"
        case .hiking: return "徒步"
        case .cycling: return "骑车"
        case .swimming: return "游泳"
        case .traditionalStrengthTraining, .functionalStrengthTraining: return "力量训练"
        case .highIntensityIntervalTraining: return "高强度间歇"
        case .yoga: return "瑜伽"
        case .pilates: return "普拉提"
        case .elliptical: return "椭圆机"
        case .rowing: return "划船"
        case .stairClimbing, .stairs: return "爬楼"
        case .coreTraining: return "核心训练"
        case .dance, .cardioDance, .socialDance: return "舞蹈"
        case .badminton: return "羽毛球"
        case .tableTennis: return "乒乓球"
        case .tennis: return "网球"
        case .basketball: return "篮球"
        case .soccer: return "足球"
        case .mindAndBody, .flexibility, .cooldown: return "舒缓拉伸"
        default: return "其他训练"
        }
    }
}
#endif

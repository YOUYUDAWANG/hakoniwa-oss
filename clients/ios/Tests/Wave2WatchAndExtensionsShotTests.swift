import SwiftUI
import UIKit
import WidgetKit
import XCTest
@testable import Hibi

@MainActor
final class Wave2WatchAndExtensionsShotTests: XCTestCase {
    private var watchDir: String { ProcessInfo.processInfo.environment["HK_WATCH_SHOT_DIR"] ?? "" }
    private var extDir: String { ProcessInfo.processInfo.environment["HK_EXT_SHOT_DIR"] ?? "" }

    func testWatchUltra2MetricsAndPureAudioBackgroundContract() throws {
        XCTAssertGreaterThanOrEqual(WatchUltra2Metrics.horizontalInset, 18, "Ultra 2 左右圆角避让必须 ≥ 18pt")
        XCTAssertGreaterThanOrEqual(WatchUltra2Metrics.verticalInset, 22, "Ultra 2 上下圆角避让必须 ≥ 22pt")

        let repoWatchPlist = URL(fileURLWithPath: #filePath)
            .deletingLastPathComponent()
            .deletingLastPathComponent()
            .appendingPathComponent("Watch/Info.plist")
        if FileManager.default.fileExists(atPath: repoWatchPlist.path) {
            let plist = try XCTUnwrap(NSDictionary(contentsOf: repoWatchPlist) as? [String: Any])
            let modes = plist["UIBackgroundModes"] as? [String] ?? []
            XCTAssertEqual(modes, ["audio"], "Watch 端只允许纯音频后台保活，严禁 workout-processing 假运动圆环")
        }

        let watchSourceDir = repoWatchPlist.deletingLastPathComponent()
        let swiftFiles = (try? FileManager.default.contentsOfDirectory(at: watchSourceDir, includingPropertiesForKeys: nil)) ?? []
        for file in swiftFiles where file.pathExtension == "swift" {
            let src = (try? String(contentsOf: file, encoding: .utf8)) ?? ""
            let codeLines = src.split(separator: "\n").filter { !$0.trimmingCharacters(in: .whitespaces).hasPrefix("//") }.joined(separator: "\n")
            XCTAssertFalse(codeLines.contains("HKWorkoutSession"), "\(file.lastPathComponent) 严禁创建假运动会话产生误导圆环")
        }
    }

    private func renderWatchFace<V: View>(_ name: String, _ view: V, drawBezelGuide: Bool = false) throws {
        guard !watchDir.isEmpty else { return }
        try FileManager.default.createDirectory(atPath: watchDir, withIntermediateDirectories: true)
        let size = CGSize(width: WatchUltra2Metrics.designWidth, height: WatchUltra2Metrics.designHeight)
        let framed = ZStack {
            Color.black
            view
            if drawBezelGuide {
                RoundedRectangle(cornerRadius: 38, style: .continuous)
                    .strokeBorder(Color.cyan.opacity(0.65), lineWidth: 1)
                Rectangle()
                    .strokeBorder(Color.orange.opacity(0.45), style: StrokeStyle(lineWidth: 0.75, dash: [3, 3]))
                    .padding(.horizontal, WatchUltra2Metrics.horizontalInset)
                    .padding(.vertical, WatchUltra2Metrics.verticalInset)
            }
        }
        .frame(width: size.width, height: size.height)
        .environment(\.colorScheme, .dark)

        let renderer = ImageRenderer(content: framed)
        renderer.scale = 2.0
        let img = try XCTUnwrap(renderer.uiImage)
        let png = try XCTUnwrap(img.pngData())
        try png.write(to: URL(fileURLWithPath: "\(watchDir)/\(name).png"))
    }

    private func renderHostedView<V: View>(
        _ name: String,
        size: CGSize,
        style: UIUserInterfaceStyle,
        category: UIContentSizeCategory = .large,
        _ view: V
    ) throws {
        guard !extDir.isEmpty,
              let scene = UIApplication.shared.connectedScenes.compactMap({ $0 as? UIWindowScene }).first else { return }
        try FileManager.default.createDirectory(atPath: extDir, withIntermediateDirectories: true)
        let window = UIWindow(windowScene: scene)
        window.frame = CGRect(origin: .zero, size: size)
        window.overrideUserInterfaceStyle = style
        let host = UIHostingController(rootView: view)
        host.overrideUserInterfaceStyle = style
        host.traitOverrides.preferredContentSizeCategory = category
        window.rootViewController = host
        window.makeKeyAndVisible()
        RunLoop.main.run(until: Date().addingTimeInterval(0.25))
        let fmt = UIGraphicsImageRendererFormat.default()
        fmt.scale = 3.0
        let img = UIGraphicsImageRenderer(bounds: window.bounds, format: fmt).image { _ in
            window.drawHierarchy(in: window.bounds, afterScreenUpdates: true)
        }
        window.isHidden = true
        window.rootViewController = nil
        try XCTUnwrap(img.pngData()).write(to: URL(fileURLWithPath: "\(extDir)/\(name).png"))
    }

    private func renderExtensionView<V: View>(
        _ name: String,
        size: CGSize,
        scheme: ColorScheme = .light,
        typeSize: DynamicTypeSize = .large,
        _ view: V
    ) throws {
        guard !extDir.isEmpty else { return }
        try FileManager.default.createDirectory(atPath: extDir, withIntermediateDirectories: true)
        let wrapped = view
            .frame(width: size.width, height: size.height)
            .environment(\.colorScheme, scheme)
            .environment(\.dynamicTypeSize, typeSize)
        let renderer = ImageRenderer(content: wrapped)
        renderer.scale = 3.0
        let img = try XCTUnwrap(renderer.uiImage)
        let png = try XCTUnwrap(img.pngData())
        try png.write(to: URL(fileURLWithPath: "\(extDir)/\(name).png"))
    }

    private func fixedDate(_ hour: Int, _ minute: Int, _ second: Int = 38) -> Date {
        var c = DateComponents()
        c.year = 2026; c.month = 11; c.day = 27
        c.hour = hour; c.minute = minute; c.second = second
        return Calendar(identifier: .gregorian).date(from: c)!
    }

    func testRenderWatchUltra2AllStatesAndComplications() throws {
        guard !watchDir.isEmpty else { return }
        let weather = WatchWeatherSnapshot(tempC: 16, symbol: "sun.max.fill", condition: "晴", rainHint: nil)
        let rainWeather = WatchWeatherSnapshot(tempC: 12, symbol: "cloud.rain.fill", condition: "小雨", rainHint: "18:00 后有小雨，记得带伞")
        let schedCard = WatchFaceContextCard(leading: "15:00", title: "及川研组会汇报", subtitle: "早稻田 63 号馆", progress: nil, accent: .bone, isFocus: false)
        let focusCard = WatchFaceContextCard(leading: "18:42", title: "一起做 · 写实验小结", subtitle: nil, progress: 0.74, accent: .amber, isFocus: true)
        let pendCard = WatchFaceContextCard(leading: "拍板", title: "留完整那篇日记草稿", subtitle: "比对过了，九成重合", progress: nil, accent: .amber, isFocus: false)

        let baseIdle = WatchFaceState(
            now: fixedDate(10, 09), isRecording: false, flagged: false, needsAttention: false,
            dimmed: false, schedule: "15:00 及川研组会汇报", battery: 86, sunFill: 0,
            weather: weather, heartRate: 68, stepsToday: 6420, contextCard: schedCard
        )
        var recState = baseIdle; recState.isRecording = true; recState.sunFill = 1; recState.contextCard = focusCard
        var markState = recState; markState.flagged = true
        var pendState = recState; pendState.contextCard = pendCard
        var warnState = baseIdle; warnState.needsAttention = true; warnState.battery = 16; warnState.weather = rainWeather
        var talkPulse = recState; talkPulse.listeningPulse = true
        var aodState = recState; aodState.dimmed = true

        try renderWatchFace("01-modular-idle", WatchFaceModularUltra(state: baseIdle))
        try renderWatchFace("02-modular-rec-focus", WatchFaceModularUltra(state: recState))
        try renderWatchFace("03-modular-mark", WatchFaceModularUltra(state: markState))
        try renderWatchFace("04-modular-pend", WatchFaceModularUltra(state: pendState))
        try renderWatchFace("05-modular-warn", WatchFaceModularUltra(state: warnState))
        try renderWatchFace("06-modular-talk-pulse", WatchFaceModularUltra(state: talkPulse))
        try renderWatchFace("07-modular-aod", WatchFaceModularUltra(state: aodState))
        try renderWatchFace("08-modular-bezel-guide", WatchFaceModularUltra(state: markState), drawBezelGuide: true)

        try renderWatchFace("09-numerals-sched", WatchFaceSunNumerals(state: baseIdle), drawBezelGuide: true)
        try renderWatchFace("10-numerals-rec", WatchFaceSunNumerals(state: recState))
        try renderWatchFace("11-numerals-aod", WatchFaceSunNumerals(state: aodState))

        var nightState = recState; nightState.now = fixedDate(21, 35)
        try renderWatchFace("12-horizon-day", WatchFaceSolarHorizon(state: baseIdle), drawBezelGuide: true)
        try renderWatchFace("13-horizon-night-rec", WatchFaceSolarHorizon(state: nightState))
        try renderWatchFace("14-horizon-aod", WatchFaceSolarHorizon(state: aodState))
        try renderWatchFace("15-complications", WatchComplicationPreviewPage(), drawBezelGuide: true)
    }

    func testRenderWidgetsLiveActivityAndShareExtensionWithAXDynamicType() throws {
        guard !extDir.isEmpty else { return }
        let snap = SharedDeskWidgetSnapshot(
            reasonNote: "今晚只把立牌寄掉就行，别的我先替你压着。",
            pendingCount: 2,
            nextScheduleTitle: "及川研组会汇报",
            nextScheduleStartAt: ISO8601DateFormatter().string(from: Calendar.current.date(byAdding: .day, value: 1, to: Date())!),
            nextScheduleEndAt: nil, nextScheduleAllDay: false, calendarNote: nil,
            nextScheduleLocation: "早稻田 63 号馆",
            herLine: "在台面守着",
            updatedAt: Date()
        )
        let entry = SpaceDeskEntry(date: Date(), snapshot: snap)

        let smallLight = HibiDeskWidgetView(entry: entry, familyOverride: .systemSmall).padding(15)
            .background(Color(red: 0.98, green: 0.97, blue: 0.95), in: RoundedRectangle(cornerRadius: 24, style: .continuous))
        let smallDark = HibiDeskWidgetView(entry: entry, familyOverride: .systemSmall).padding(15)
            .background(Color(red: 0.09, green: 0.085, blue: 0.08), in: RoundedRectangle(cornerRadius: 24, style: .continuous))
        try renderExtensionView("01-widget-small-light", size: CGSize(width: 170, height: 170), scheme: .light, smallLight)
        try renderExtensionView("02-widget-small-dark", size: CGSize(width: 170, height: 170), scheme: .dark, smallDark)

        let medView = HibiDeskWidgetView(entry: entry, familyOverride: .systemMedium).padding(16)
        try renderExtensionView(
            "03-widget-medium-light", size: CGSize(width: 364, height: 170), scheme: .light,
            medView.background(Color(red: 0.98, green: 0.97, blue: 0.95), in: RoundedRectangle(cornerRadius: 24, style: .continuous))
        )
        try renderExtensionView(
            "04-widget-medium-dark", size: CGSize(width: 364, height: 170), scheme: .dark,
            medView.background(Color(red: 0.09, green: 0.085, blue: 0.08), in: RoundedRectangle(cornerRadius: 24, style: .continuous))
        )
        try renderExtensionView(
            "04b-widget-lock-rect", size: CGSize(width: 172, height: 64), scheme: .dark,
            HibiDeskWidgetView(entry: entry, familyOverride: .accessoryRectangular).padding(8)
                .background(Color.black, in: RoundedRectangle(cornerRadius: 14, style: .continuous))
        )

        let live = HakoniwaLiveActivityWidget()
        let lsWorking = HakoniwaCaptureAttributes.ContentState(mode: .working, isRunning: true, targetDate: nil, needsAttention: false)
        let lsFocus = HakoniwaCaptureAttributes.ContentState(mode: .focus, isRunning: true, targetDate: Date().addingTimeInterval(1480), needsAttention: false)
        let lsNeedsLook = HakoniwaCaptureAttributes.ContentState(mode: .needsLook, isRunning: false, targetDate: nil, needsAttention: true)
        for (name, st) in [("05-live-working", lsWorking), ("06-live-focus", lsFocus), ("07-live-needslook", lsNeedsLook)] {
            try renderExtensionView(
                name, size: CGSize(width: 370, height: 84), scheme: .dark,
                live.lockScreenView(state: st)
                    .background(Color(red: 0.07, green: 0.067, blue: 0.063), in: RoundedRectangle(cornerRadius: 22, style: .continuous))
            )
        }

        let share = ShareSessionModel()
        share.loadingItems = false
        share.pageTitle = "早稲田大学 及川研究室 ゼミ発表資料案内"
        share.sharedText = "木曜15時より63号館にて進捗報告を行います。実験結果の比較図を添付してください。"
        share.sharedURL = "https://example.com/fsci/oikawa-lab/seminar-2026"
        share.note = "帮我记进今天下午组会准备事项"

        try renderHostedView("08-share-light", size: CGSize(width: 393, height: 480), style: .light, ShareSheetView(model: share, onCancel: {}, onComplete: {}))
        try renderHostedView("09-share-dark", size: CGSize(width: 393, height: 480), style: .dark, ShareSheetView(model: share, onCancel: {}, onComplete: {}))
        try renderHostedView(
            "10-share-ax5-light", size: CGSize(width: 393, height: 480), style: .light,
            category: .accessibilityExtraExtraExtraLarge,
            ShareSheetView(model: share, onCancel: {}, onComplete: {})
        )
    }
}

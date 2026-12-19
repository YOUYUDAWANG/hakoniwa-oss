import SwiftUI

@main
struct HibiApp: App {
    @UIApplicationDelegateAdaptor(AppDelegate.self) private var appDelegate
    @StateObject private var model = AppModel.shared
    @State private var life = HakoniwaModel.shared
    @Environment(\.scenePhase) private var phase

    var body: some Scene {
        WindowGroup {
            RootView()
                .environmentObject(model)
                .environment(life)
                .environmentObject(model.store)
                .environmentObject(model.recorder)
                .environmentObject(model.watch)
                .task {
                    guard NSClassFromString("XCTestCase") == nil else { return }
                    AppDelegate.wireWatchCompanionIfNeeded()
                    Task {
                        _ = await WeatherBriefService.shared.refreshIfNeeded()
                        life.syncWidgetSnapshot()
                    }
                    await model.launch()
                }
        }
        .onChange(of: phase) { _, p in
            if p == .active {
                Task {
                    APNsPushBridge.shared.refreshOnActive()
                    _ = await WeatherBriefService.shared.refreshIfNeeded()
                    await model.process()
                    await life.handleAppBecameActive()
                    life.syncWidgetSnapshot()
                }
            }
        }
        .backgroundTask(.appRefresh(AppModel.bgTask)) {
            await model.handleBackground()
        }
    }
}

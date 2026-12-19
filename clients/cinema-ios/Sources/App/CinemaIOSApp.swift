import SwiftUI
import UIKit

@MainActor
final class CinemaOrientationController {
    static let shared = CinemaOrientationController()
    var allowedMask: UIInterfaceOrientationMask = .portrait

    func lockPortrait() {
        apply(mask: .portrait, preferred: .portrait)
    }

    func allowPlaybackRotation(preferLandscape: Bool = true) {
        apply(
            mask: [.portrait, .landscapeLeft, .landscapeRight],
            preferred: preferLandscape ? .landscapeRight : nil
        )
    }

    func lockLandscape(_ orientation: UIInterfaceOrientationMask = .landscape) {
        apply(mask: orientation, preferred: orientation)
    }

    private func apply(mask: UIInterfaceOrientationMask, preferred: UIInterfaceOrientationMask?) {
        allowedMask = mask
        let scenes = UIApplication.shared.connectedScenes.compactMap { $0 as? UIWindowScene }
        for scene in scenes {
            if let root = scene.keyWindow?.rootViewController {
                root.setNeedsUpdateOfSupportedInterfaceOrientations()
                root.presentedViewController?.setNeedsUpdateOfSupportedInterfaceOrientations()
            }
            if let preferred {
                let prefs = UIWindowScene.GeometryPreferences.iOS(interfaceOrientations: preferred)
                scene.requestGeometryUpdate(prefs) { _ in }
            }
        }
    }
}

final class CinemaIOSAppDelegate: NSObject, UIApplicationDelegate {
    func application(
        _ application: UIApplication,
        supportedInterfaceOrientationsFor window: UIWindow?
    ) -> UIInterfaceOrientationMask {
        CinemaOrientationController.shared.allowedMask
    }
}

@main
struct CinemaIOSApp: App {
    @UIApplicationDelegateAdaptor(CinemaIOSAppDelegate.self) private var appDelegate
    @State private var store = CinemaStore()

    init() {
        UserDefaults.standard.register(defaults: ["AppleLanguages": ["zh-Hans", "ja", "en"]])
    }

    var body: some Scene {
        WindowGroup {
            CinemaIOSRootView()
                .environment(store)
                .preferredColorScheme(.dark)
                .tint(CinemaIOSTheme.amberGlow)
                .task {
                    await store.restoreSessionIfPossible()
                }
                .onOpenURL { url in
                    store.handleDeepLink(url)
                }
        }
    }
}

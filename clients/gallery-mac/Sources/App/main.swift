import AppKit

// 独立 macOS「看图」应用入口（Bundle ID: org.hakoniwa.gallery）
MainActor.assumeIsolated {
    let app = NSApplication.shared
    let delegate = GalleryAppDelegate()
    app.delegate = delegate
    app.setActivationPolicy(.regular)
    app.run()
}

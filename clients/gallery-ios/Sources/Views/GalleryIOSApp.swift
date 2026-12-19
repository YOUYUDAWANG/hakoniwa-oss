import SwiftUI

@main
struct GalleryIOSApp: App {
    @State private var store = GalleryIOSStore()
    @AppStorage("galleryIOSColorScheme") private var preferredScheme: String = "dark"

    var body: some Scene {
        WindowGroup {
            GalleryIOSContentView(store: store, preferredScheme: $preferredScheme)
                .preferredColorScheme(resolvedScheme)
                .task {
                    await store.bootstrap()
                }
                .onOpenURL { url in
                    handleDeepLink(url)
                }
        }
    }

    private var resolvedScheme: ColorScheme? {
        switch preferredScheme {
        case "light": return .light
        case "dark": return .dark
        default: return nil
        }
    }

    private func handleDeepLink(_ url: URL) {
        guard url.scheme?.lowercased() == "hkgallery" else { return }
        let raw = (url.host?.isEmpty == false ? url.host : nil) ?? url.path
        let target = raw.trimmingCharacters(in: CharacterSet(charactersIn: "/")).lowercased()
        switch target {
        case "mine": store.selectedTab = .mine
        case "pixiv": store.selectedTab = .pixiv
        case "pinterest": store.selectedTab = .pinterest
        case "manga": store.selectedTab = .manga
        default: break
        }
    }
}

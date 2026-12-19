import SwiftUI

@main
struct YinqiApp: App {
    private let store: YinqiStore
    @Environment(\.scenePhase) private var scenePhase

    init() {
        self.store = YinqiStore.liveShared
    }

    var body: some Scene {
        WindowGroup {
            Group {
                if store.canEnterApp {
                    RootView(store: store)
                } else {
                    SignInView(library: store.library)
                }
            }
            .preferredColorScheme(store.appearance.preferredColorScheme)
            .background(YinqiTheme.canvas.ignoresSafeArea())
            .foregroundStyle(YinqiTheme.primary)
            .tint(YinqiTheme.primary)
            .task(id: store.library.signedIn) {
                await store.launchSession()
            }
            .onChange(of: scenePhase) { _, phase in
                store.setAppSceneActive(phase == .active)
                if phase == .active {
                    store.handleAppBecameActive()
                    store.refreshSongArtStoriesOnForeground()
                    store.refreshSongArtPreferencesOnForeground()
                }
            }
            .onReceive(NotificationCenter.default.publisher(for: UIApplication.significantTimeChangeNotification)) { _ in
                store.handleAppBecameActive()
            }
        }
    }
}

private struct SignInView: View {
    let library: MusicLibrary

    var body: some View {
        VStack(alignment: .leading, spacing: 20) {
            Image(systemName: "waveform")
                .font(.system(size: 42, weight: .light))
                .accessibilityHidden(true)
            VStack(alignment: .leading, spacing: 6) {
                Text("Tone")
                    .font(.largeTitle.weight(.bold))
                    .tracking(-0.7)
                    .accessibilityAddTraits(.isHeader)
                Text("与 Mac 版 Tone 共享曲库、电台、歌词与听歌记录")
                    .font(.subheadline)
                    .foregroundStyle(YinqiTheme.secondary)
            }
            Button {
                Task { _ = await library.signIn() }
            } label: {
                HStack {
                    if library.isSigningIn { ProgressView().tint(YinqiTheme.primaryButtonFg) }
                    Text(library.isSigningIn ? "正在登录" : "使用通行密钥登录")
                        .font(.body.weight(.semibold))
                }
                .foregroundStyle(YinqiTheme.primaryButtonFg)
                .padding(.horizontal, 20)
                .frame(minHeight: 48)
                .background(YinqiTheme.primaryButtonBg, in: .capsule)
            }
            .buttonStyle(.plain)
            .disabled(library.isSigningIn)

            if let failure = library.signInFailure {
                Text(failure.message)
                    .font(.footnote)
                    .foregroundStyle(YinqiTheme.secondary)
            }
        }
        .padding(32)
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .leading)
        .background(YinqiTheme.canvas.ignoresSafeArea())
    }
}

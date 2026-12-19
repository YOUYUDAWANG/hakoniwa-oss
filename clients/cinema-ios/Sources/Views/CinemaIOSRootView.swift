import SwiftUI

enum CinemaIOSTab: Hashable {
    case library
    case discover
    case schedule
}

struct CinemaIOSRootView: View {
    @Environment(CinemaStore.self) private var store
    @State private var selectedTab: CinemaIOSTab = .library
    @State private var showIngestSheet = false

    var body: some View {
        @Bindable var store = store
        Group {
            if store.isSignedIn {
                signedInRoot
            } else {
                CinemaIOSLoginView()
            }
        }
        .background(CinemaIOSTheme.canvas)
        .onChange(of: store.activeSection) { _, section in
            switch section {
            case .continueWatching, .library:
                selectedTab = .library
            case .discover:
                selectedTab = .discover
            case .schedule:
                selectedTab = .schedule
            case .ingest:
                showIngestSheet = true
            }
        }
        .onChange(of: selectedTab) { _, tab in
            switch tab {
            case .library:
                if store.activeSection != store.lastLibrarySection {
                    store.selectSection(store.lastLibrarySection)
                }
            case .discover:
                if store.activeSection != .discover {
                    store.selectSection(.discover)
                }
            case .schedule:
                if store.activeSection != .schedule {
                    store.selectSection(.schedule)
                }
            }
        }
        .fullScreenCover(
            isPresented: Binding(
                get: { store.playerController.isPresenting },
                set: { if !$0 { store.playerController.closeIfOpen() } }
            )
        ) {
            CinemaIOSPlayerView(coordinator: store.playerController)
                .environment(store)
        }
        .sheet(isPresented: Binding(
            get: { store.showNijikaDrawer && !store.playerController.isPresenting },
            set: { store.showNijikaDrawer = $0 }
        )) {
            CinemaIOSNijikaSheet()
                .environment(store)
                .presentationDetents([.medium, .large])
                .presentationDragIndicator(.visible)
        }
        .sheet(isPresented: $showIngestSheet, onDismiss: {
            if store.activeSection == .ingest {
                store.activeSection = store.lastLibrarySection
            }
        }) {
            NavigationStack {
                CinemaIOSIngestView()
                    .toolbar {
                        ToolbarItem(placement: .topBarTrailing) {
                            Button("完成") { showIngestSheet = false }
                        }
                    }
            }
            .environment(store)
            .preferredColorScheme(.dark)
        }
    }

    private var signedInRoot: some View {
        ZStack(alignment: .bottom) {
            TabView(selection: $selectedTab) {
                Tab("影库", systemImage: "film.stack", value: CinemaIOSTab.library) {
                    CinemaIOSLibraryView(onOpenIngest: {
                        store.selectSection(.ingest)
                        showIngestSheet = true
                    })
                }
                Tab("探索", systemImage: "safari", value: CinemaIOSTab.discover) {
                    CinemaIOSDiscoveryTabView(onOpenIngest: {
                        store.selectSection(.ingest)
                        showIngestSheet = true
                    })
                }
                Tab("追番", systemImage: "calendar", value: CinemaIOSTab.schedule) {
                    CinemaIOSScheduleTabView(onOpenIngest: {
                        store.selectSection(.ingest)
                        showIngestSheet = true
                    })
                }
            }
            .tabBarMinimizeBehavior(.onScrollDown)

            if let toast = store.toast {
                HStack(spacing: 10) {
                    Image(systemName: toast.isError ? "exclamationmark.circle.fill" : "checkmark.circle.fill")
                        .foregroundStyle(toast.isError ? CinemaIOSTheme.danger : CinemaIOSTheme.emerald)
                    Text(verbatim: toast.message)
                        .font(.system(size: 13, weight: .medium))
                        .foregroundStyle(CinemaIOSTheme.primary)
                        .lineLimit(2)
                    if let label = toast.actionLabel, let act = toast.action {
                        Button(label) {
                            act()
                            store.dismissToast()
                        }
                        .font(.system(size: 12.5, weight: .semibold))
                        .foregroundStyle(CinemaIOSTheme.amberGlow)
                    }
                }
                .padding(.horizontal, 16)
                .padding(.vertical, 10)
                .cinemaGlassCapsule()
                .shadow(color: .black.opacity(0.42), radius: 14, y: 6)
                .padding(.horizontal, 16)
                .padding(.bottom, 74)
                .transition(.move(edge: .bottom).combined(with: .opacity))
            }
        }
        .animation(.snappy(duration: 0.24), value: store.toast?.id)
    }
}

import AppKit
import SwiftUI

@main
struct CinemaApp: App {
    @NSApplicationDelegateAdaptor(CinemaAppDelegate.self) private var appDelegate
    @State private var store = CinemaStore()

    init() {
        // 仅在本应用域固化简中优先回退顺序（不改系统语言），防止 ASS 写死 Arial/Helvetica 时 CoreText 在 ja-JP 环境下先回退日文字体造成中日混拼
        if UserDefaults.standard.object(forKey: "AppleLanguages") == nil {
            UserDefaults.standard.set(["zh-Hans", "ja", "en"], forKey: "AppleLanguages")
        }
    }

    var body: some Scene {
        WindowGroup("影厅") {
            RootView()
                .environment(store)
                .preferredColorScheme(.dark)
                .frame(minWidth: 1020, minHeight: 680)
                .background(CinemaTheme.canvas)
                .task {
                    appDelegate.store = store
                    await store.restoreSessionIfPossible()
                }
                .onOpenURL { url in
                    store.handleDeepLink(url)
                }
                .handlesExternalEvents(preferring: ["*"], allowing: ["*"])
        }
        .windowStyle(.hiddenTitleBar)
        .defaultSize(width: 1380, height: 880)
        .commands {
            // 保持菜单结构 100% 静态（不在命令构建期读取 @Observable store 字段），避免切页/选集时触发 AppKit 重建整条 MainMenu 卡主线程
            CommandGroup(replacing: .newItem) {}
            CommandMenu("影厅") {
                Button("全局统一搜索") {
                    guard store.isSignedIn else { return }
                    withAnimation(.easeOut(duration: 0.14)) {
                        store.showCommandPalette.toggle()
                    }
                }
                .keyboardShortcut("k", modifiers: .command)

                Button("搜索当前页") {
                    guard store.isSignedIn else { return }
                    store.requestSearchFocus()
                }
                .keyboardShortcut("f", modifiers: .command)

                Button("刷新当前页") {
                    guard store.isSignedIn else { return }
                    Task { await store.refreshCurrentView() }
                }
                .keyboardShortcut("r", modifiers: .command)

                Button("返回上一页") {
                    if store.quickLookCard != nil {
                        store.quickLookCard = nil
                    } else if store.detailPerson != nil || !store.detailStack.isEmpty || store.discovery.selected != nil {
                        store.popDetail()
                    } else if store.activeSection == .schedule && store.discovery.archiveOpen {
                        store.discovery.archiveOpen = false
                    }
                }
                .keyboardShortcut("[", modifiers: .command)

                Divider()

                Button("放大海报网格") {
                    guard store.isSignedIn else { return }
                    store.adjustPosterScale(delta: 0.1)
                }
                .keyboardShortcut("=", modifiers: .command)

                Button("缩小海报网格") {
                    guard store.isSignedIn else { return }
                    store.adjustPosterScale(delta: -0.1)
                }
                .keyboardShortcut("-", modifiers: .command)

                Button("重置海报大小") {
                    guard store.isSignedIn else { return }
                    store.resetPosterScale()
                }
                .keyboardShortcut("0", modifiers: .command)

                Divider()

                Button("继续观看") {
                    guard store.isSignedIn else { return }
                    store.selectSection(.continueWatching)
                }
                .keyboardShortcut("1", modifiers: .command)

                Button("探索") {
                    guard store.isSignedIn else { return }
                    store.selectSection(.discover)
                }
                .keyboardShortcut("2", modifiers: .command)

                Button("追番放送表") {
                    guard store.isSignedIn else { return }
                    store.discovery.archiveOpen = false
                    store.selectSection(.schedule)
                }
                .keyboardShortcut("3", modifiers: .command)

                Button("资源与入库任务") {
                    guard store.isSignedIn else { return }
                    store.selectSection(.ingest)
                }
                .keyboardShortcut("4", modifiers: .command)

                Divider()

                Button("问虹夏") {
                    guard store.isSignedIn else { return }
                    withAnimation(.easeOut(duration: 0.18)) {
                        store.showNijikaDrawer.toggle()
                    }
                }
                .keyboardShortcut("n", modifiers: [.command, .shift])

                Divider()

                Button("退出登录") {
                    guard store.isSignedIn else { return }
                    store.signOut()
                }
            }

            CommandMenu("播放") {
                Button("播放 / 暂停") {
                    guard store.playerController.isOpen else { return }
                    store.playerController.togglePauseFromMenu()
                }

                Button("快退 10 秒") {
                    store.playerController.sendPlayerShortcutFromMenu("rewind")
                }

                Button("快进 10 秒") {
                    store.playerController.sendPlayerShortcutFromMenu("forward")
                }

                Divider()

                Button("减速 -0.25×") {
                    store.playerController.sendPlayerShortcutFromMenu("speed_down")
                }

                Button("加速 +0.25×") {
                    store.playerController.sendPlayerShortcutFromMenu("speed_up")
                }

                Button("恢复 1× 常速") {
                    store.playerController.sendPlayerShortcutFromMenu("speed_reset")
                }

                Button("静音 / 取消静音") {
                    store.playerController.sendPlayerShortcutFromMenu("mute")
                }

                Divider()

                Button("上一集") {
                    guard store.playerController.isOpen else { return }
                    store.playerController.stepEpisodeFromMenu(delta: -1)
                }
                .keyboardShortcut(.leftArrow, modifiers: .command)

                Button("下一集") {
                    guard store.playerController.isOpen else { return }
                    store.playerController.stepEpisodeFromMenu(delta: 1)
                }
                .keyboardShortcut(.rightArrow, modifiers: .command)

                Button("跳过片头 / 下一章节") {
                    store.playerController.sendPlayerShortcutFromMenu("skip_intro")
                }

                Divider()

                Button("切换字幕轨") {
                    store.playerController.sendPlayerShortcutFromMenu("cycle_sub")
                }

                Button("切换音轨") {
                    store.playerController.sendPlayerShortcutFromMenu("cycle_audio")
                }

                Button("截图") {
                    store.playerController.sendPlayerShortcutFromMenu("screenshot")
                }

                Divider()

                Button("切换铺满刘海全屏") {
                    guard store.playerController.isOpen else { return }
                    store.playerController.toggleFullscreenFromMenu()
                }
                .keyboardShortcut("f", modifiers: [.control, .command])

                Button("迷你悬浮小窗") {
                    guard store.playerController.isOpen else { return }
                    store.playerController.toggleMiniModeFromMenu()
                }
                .keyboardShortcut("t", modifiers: [.shift, .command])

                Button("窗口置顶") {
                    guard store.playerController.isOpen else { return }
                    store.playerController.toggleFloatOnTopFromMenu()
                }
                .keyboardShortcut("t", modifiers: [.control, .command])

                Divider()

                Button("播放器快捷键一览") {
                    store.playerController.sendPlayerShortcutFromMenu("shortcuts")
                }
            }
        }
    }
}

final class CinemaAppDelegate: NSObject, NSApplicationDelegate {
    weak var store: CinemaStore?
    private var isFlushingForTerminate = false

    func applicationDidFinishLaunching(_ notification: Notification) {
        NSApp.appearance = NSAppearance(named: .darkAqua)
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool {
        false
    }

    @MainActor
    func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply {
        guard !isFlushingForTerminate,
              let store,
              store.playerController.hasPendingWorkOnTerminate else {
            return .terminateNow
        }
        isFlushingForTerminate = true
        Task { @MainActor in
            await store.playerController.flushBeforeTerminate(timeoutSeconds: 2.5)
            sender.reply(toApplicationShouldTerminate: true)
        }
        return .terminateLater
    }

    @MainActor
    func applicationWillTerminate(_ notification: Notification) {
        store?.playerController.closeIfOpen()
    }

    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool {
        if !flag {
            // 排除隐藏缓存着的播放窗口，始终优先唤回主「影厅」窗口
            let mainWin = NSApp.windows.first { !($0 is CinemaPlaybackWindow) && $0.canBecomeMain }
                ?? NSApp.windows.first { !($0 is CinemaPlaybackWindow) }
            mainWin?.makeKeyAndOrderFront(nil)
        }
        return true
    }
}

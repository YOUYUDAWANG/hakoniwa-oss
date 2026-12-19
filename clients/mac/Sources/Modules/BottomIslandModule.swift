import AppKit
import SwiftUI

/// Spotlight 式随叫即走指挥岛 NSPanel：默认完全隐藏（屏幕 0px 遮挡），仅在热键唤起时浮现于屏幕中上黄金区。
final class HKBottomIslandPanel: NSPanel {
    var allowKeyWindow: Bool = false
    var onEscapeKey: (() -> Void)?

    override var canBecomeKey: Bool { allowKeyWindow }
    override var canBecomeMain: Bool { false }

    override func cancelOperation(_ sender: Any?) {
        onEscapeKey?()
    }
}

/// 箱庭 2.0 · 按需唤起的 macOS Spotlight 指挥岛（彻底遵循 Zero-Passive-Bottom-Chrome 原则）。
/// - 默认状态：完全隐藏（orderOut），屏幕底边 0px 遮挡，永不压住箱庭底部输入栏或其他 App；
/// - 唤出状态（⌃⌥Space）：浮现于屏幕水平居中、距顶 24% 的 Spotlight 黄金区，采用原生 HUD 毛玻璃材质，支持随时提问/派单/开语音电话；
/// - 退场状态：按 Esc、点击岛外或失焦即刻隐身并把焦点归还给用户原本在用的 App，后台进度无缝交由顶部硬件刘海耳翼呈现。
final class BottomIslandModule: ObservableObject, HKNativeModule {
    static let shared = BottomIslandModule()

    let id = "bottom-island"
    let title = "快捷指挥岛"
    let defaultEnabled = true

    @Published private(set) var isRunning = false
    @Published private(set) var isPresented = false
    @Published var showCallView = false
    @Published var focusInputNonce: Int = 0

    var onOpenPosture: ((String) -> Void)?
    var onOpenTaskThread: ((Int) -> Void)?
    var onOpenMainWindow: (() -> Void)?

    private var panel: HKBottomIslandPanel?
    private var hosting: NSHostingView<HKBottomIslandRootView>?
    private weak var previousFrontmostApp: NSRunningApplication?
    private var screenObserver: NSObjectProtocol?
    private var resignObserver: NSObjectProtocol?
    private var localKeyMonitor: Any?

    private let panelWidth: CGFloat = 560
    private let panelHeight: CGFloat = 316

    private init() {}

    func start() {
        guard !isRunning else { return }
        isRunning = true

        MainActor.assumeIsolated {
            NotchCurtainClient.shared.startPolling()
        }

        let panel = HKBottomIslandPanel(
            contentRect: targetFrame(),
            styleMask: [.borderless, .nonactivatingPanel],
            backing: .buffered,
            defer: false
        )
        panel.isFloatingPanel = true
        panel.level = .floating
        panel.backgroundColor = .clear
        panel.isOpaque = false
        panel.hasShadow = false
        panel.ignoresMouseEvents = false
        panel.hidesOnDeactivate = false
        panel.isMovable = false
        panel.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .ignoresCycle]
        panel.onEscapeKey = { [weak self] in
            self?.dismiss(restorePreviousApp: true)
        }

        let rootView = MainActor.assumeIsolated {
            HKBottomIslandRootView(
                module: self,
                curtain: NotchCurtainClient.shared,
                call: VoiceCallEngine.shared
            )
        }
        let hosting = NSHostingView(rootView: rootView)
        hosting.wantsLayer = true
        hosting.layer?.backgroundColor = NSColor.clear.cgColor
        panel.contentView = hosting
        // 严格遵守 Zero-Passive-Bottom-Chrome：启动后默认保持隐藏，屏幕 0px 遮挡
        panel.orderOut(nil)

        self.panel = panel
        self.hosting = hosting

        screenObserver = NotificationCenter.default.addObserver(
            forName: NSApplication.didChangeScreenParametersNotification,
            object: nil,
            queue: .main
        ) { [weak self] _ in
            guard let self, self.isPresented else { return }
            self.panel?.setFrame(self.targetFrame(), display: true)
        }

        resignObserver = NotificationCenter.default.addObserver(
            forName: NSApplication.didResignActiveNotification,
            object: nil,
            queue: .main
        ) { [weak self] _ in
            guard let self, self.isPresented else { return }
            self.dismiss(restorePreviousApp: false)
        }

        localKeyMonitor = NSEvent.addLocalMonitorForEvents(matching: .keyDown) { [weak self] ev in
            guard let self, self.isPresented, ev.keyCode == 53 else { return ev }
            self.dismiss(restorePreviousApp: true)
            return nil
        }
    }

    func stop() {
        guard isRunning else { return }
        isRunning = false
        isPresented = false
        showCallView = false
        previousFrontmostApp = nil

        if let obs = screenObserver {
            NotificationCenter.default.removeObserver(obs)
            screenObserver = nil
        }
        if let obs = resignObserver {
            NotificationCenter.default.removeObserver(obs)
            resignObserver = nil
        }
        if let mon = localKeyMonitor {
            NSEvent.removeMonitor(mon)
            localKeyMonitor = nil
        }
        panel?.orderOut(nil)
        panel = nil
        hosting = nil
    }

    func toggleCommandIsland() {
        if isPresented {
            dismiss(restorePreviousApp: true)
        } else {
            summon(focusInput: true)
        }
    }

    func summon(focusInput: Bool = true) {
        if !isRunning { start() }
        guard let panel else { return }
        if let front = NSWorkspace.shared.frontmostApplication,
           front.bundleIdentifier != Bundle.main.bundleIdentifier {
            previousFrontmostApp = front
        }
        isPresented = true
        panel.allowKeyWindow = true
        panel.setFrame(targetFrame(), display: true)
        panel.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
        if focusInput {
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.05) { [weak self] in
                self?.focusInputNonce += 1
            }
        }
        Task { @MainActor in
            await NotchCurtainClient.shared.refreshAll()
        }
    }

    func dismiss(restorePreviousApp: Bool) {
        guard let panel else { return }
        isPresented = false
        showCallView = false
        panel.allowKeyWindow = false
        panel.orderOut(nil)
        if restorePreviousApp, let prev = previousFrontmostApp {
            prev.activate()
        }
        previousFrontmostApp = nil
    }

    private func targetFrame() -> NSRect {
        let screen = NSScreen.main ?? NSScreen.screens.first
        let vis = screen?.visibleFrame ?? NSRect(x: 0, y: 0, width: 1440, height: 900)
        let x = round(vis.midX - panelWidth / 2)
        let topOffset = round(vis.height * 0.22)
        let y = round(vis.maxY - topOffset - panelHeight)
        return NSRect(x: x, y: max(vis.minY + 80, y), width: panelWidth, height: panelHeight)
    }
}

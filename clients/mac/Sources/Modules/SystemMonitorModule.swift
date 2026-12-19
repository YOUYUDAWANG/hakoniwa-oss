import AppKit
import SwiftUI

/// 箱庭原生模块 1：电脑信息与超窄菜单栏网速监控。
@objc(HKSystemMonitorModule)
final class SystemMonitorModule: NSObject, HKNativeModule, NSPopoverDelegate {
    static let moduleID = "system_monitor"
    static let shared = SystemMonitorModule()

    let id = SystemMonitorModule.moduleID
    let title = "本机状态与网速"
    let defaultEnabled = true
    private(set) var isRunning = false

    private let metrics = HKSystemMetrics.shared
    private var statusItem: NSStatusItem?
    private var barView: HKCompactStatusBarView?
    private var popover: NSPopover?
    private var hostingController: NSHostingController<HKSystemMonitorPopoverView>?
    private var eventMonitor: Any?

    func start() {
        guard !isRunning else { return }
        isRunning = true

        let item = NSStatusBar.system.statusItem(withLength: 50)
        item.autosaveName = "org.hakoniwa.hakoniwa.sysmon"
        let view = HKCompactStatusBarView(frame: NSRect(x: 0, y: 0, width: 50, height: 22))
        if let button = item.button {
            button.title = ""
            button.image = nil
            view.translatesAutoresizingMaskIntoConstraints = false
            button.addSubview(view)
            NSLayoutConstraint.activate([
                view.leadingAnchor.constraint(equalTo: button.leadingAnchor),
                view.trailingAnchor.constraint(equalTo: button.trailingAnchor),
                view.topAnchor.constraint(equalTo: button.topAnchor),
                view.bottomAnchor.constraint(equalTo: button.bottomAnchor),
            ])
            button.target = self
            button.action = #selector(handleClick(_:))
            button.sendAction(on: [.leftMouseUp, .rightMouseUp])
        }
        self.statusItem = item
        self.barView = view

        let pop = NSPopover()
        pop.behavior = .transient
        pop.animates = true
        pop.delegate = self
        let hosting = NSHostingController(
            rootView: HKSystemMonitorPopoverView(
                metrics: metrics,
                moduleManager: HKModuleManager.shared,
                vault: MenuBarVaultModule.shared,
                music: MusicWidgetBridge.shared,
                onClose: { [weak self] in self?.closePopover() },
                onResizeNeeded: { [weak self] in self?.updatePopoverSize() }
            )
        )
        hosting.sizingOptions = [.preferredContentSize]
        pop.contentViewController = hosting
        self.hostingController = hosting
        self.popover = pop

        metrics.onStatusBarNeedsUpdate = { [weak self] in
            self?.refreshBar()
        }
        metrics.start()
        refreshBar()
    }

    func stop() {
        guard isRunning else { return }
        isRunning = false
        closePopover()
        metrics.stop()
        metrics.onStatusBarNeedsUpdate = nil
        if let item = statusItem {
            NSStatusBar.system.removeStatusItem(item)
        }
        statusItem = nil
        barView = nil
        popover = nil
        hostingController = nil
    }

    /// 供箱庭网页端按需请求本机状态：模块停用时绝不触发采集，直接返回停用状态。
    func requestSystemInfoForWeb() {
        if isRunning {
            metrics.refreshFullSnapshot(publish: true)
        } else {
            HKModuleManager.shared.onSystemInfoSnapshot?(metrics.disabledSnapshotDictionary())
        }
    }

    func togglePopover() {
        guard isRunning else { return }
        if popover?.isShown == true {
            closePopover()
        } else {
            showPopover()
        }
    }

    private func updatePopoverSize() {
        guard let pop = popover, let hosting = hostingController else { return }
        let fit = hosting.sizeThatFits(in: NSSize(width: 328, height: 760))
        pop.contentSize = NSSize(width: max(fit.width, 328), height: max(fit.height, 260))
    }

    func showPopover() {
        guard isRunning, let pop = popover else { return }
        MenuBarVaultModule.shared.refreshAppList(applyRestriction: false)
        updatePopoverSize()
        // 优先从可见的菜单栏状态项弹出；铺刘海全屏隐藏菜单栏时，回退从主窗口右上角弹出。
        if let button = statusItem?.button,
           let btnWin = button.window,
           btnWin.isVisible,
           btnWin.occlusionState.contains(.visible) {
            pop.show(relativeTo: button.bounds, of: button, preferredEdge: .minY)
            pop.contentViewController?.view.window?.makeKey()
            return
        }
        if let anchorWin = NSApp.keyWindow ?? NSApp.windows.first(where: { $0.isVisible && $0.canBecomeMain }),
           let contentView = anchorWin.contentView {
            let anchorRect = NSRect(x: max(contentView.bounds.maxX - 36, 0), y: max(contentView.bounds.maxY - 36, 0), width: 24, height: 24)
            pop.show(relativeTo: anchorRect, of: contentView, preferredEdge: .minY)
            pop.contentViewController?.view.window?.makeKey()
        }
    }

    func closePopover() {
        popover?.performClose(nil)
    }

    func popoverWillShow(_ notification: Notification) {
        metrics.isPopoverOpen = true
        startEventMonitor()
    }

    func popoverDidClose(_ notification: Notification) {
        metrics.isPopoverOpen = false
        metrics.isProcessTabActive = false
        stopEventMonitor()
    }

    private func refreshBar() {
        guard let item = statusItem, let view = barView else { return }
        let up = HKSystemMetrics.compactSpeed(metrics.uploadBps)
        let down = HKSystemMetrics.compactSpeed(metrics.downloadBps)
        let mode = metrics.displayMode
        let targetWidth: CGFloat
        var rightText: String? = nil
        var rightHighlight = false
        switch mode {
        case .networkOnly:
            targetWidth = 50
        case .networkAndCPU:
            targetWidth = 78
            let cpu = Int(metrics.cpuUsage.rounded())
            rightText = "\(cpu)%"
            rightHighlight = cpu >= 80
        case .networkAndToken:
            targetWidth = 98
            let rate = metrics.tokenFlow.effectiveTokensPerSec
            rightText = HKTokenFlowMonitor.compactRatePerSec(rate)
            rightHighlight = rate >= 10
        case .networkAndCost:
            targetWidth = 96
            let cost = metrics.tokenFlow.todayCostUSD
            rightText = metrics.tokenFlow.available ? HKTokenFlowMonitor.compactBarUSD(cost) : "$—"
            rightHighlight = cost >= 1.0
        }
        if abs(item.length - targetWidth) > 0.5 {
            item.length = targetWidth
        }
        let hasOfflineNode = metrics.tokenFlow.nodes.contains { $0.status == "offline" }
        let statusDot: NSColor?
        if hasOfflineNode {
            statusDot = NSColor(srgbRed: 0.90, green: 0.34, blue: 0.32, alpha: 0.95)
        } else if metrics.keepAwakeEnabled {
            statusDot = NSColor(srgbRed: 0.14, green: 0.68, blue: 0.50, alpha: 0.95)
        } else {
            statusDot = nil
        }
        view.update(
            upText: up,
            downText: down,
            upActive: metrics.uploadBps >= 1024,
            downActive: metrics.downloadBps >= 1024,
            rightBadge: rightText,
            rightHighlight: rightHighlight,
            statusDotColor: statusDot
        )
    }

    @objc private func handleClick(_ sender: NSStatusBarButton) {
        if let ev = NSApp.currentEvent, ev.type == .rightMouseUp {
            showContextMenu(sender)
            return
        }
        togglePopover()
    }

    private func showContextMenu(_ sender: NSStatusBarButton) {
        guard let item = statusItem else { return }
        let menu = NSMenu()

        let openItem = NSMenuItem(title: "打开箱庭", action: #selector(openMainWindow), keyEquivalent: "")
        openItem.target = self
        menu.addItem(openItem)

        menu.addItem(.separator())

        let nextMode: HKBarDisplayMode = {
            let all = HKBarDisplayMode.allCases
            if let idx = all.firstIndex(of: metrics.displayMode) {
                return all[(idx + 1) % all.count]
            }
            return .networkOnly
        }()
        let modeItem = NSMenuItem(title: "菜单栏切换为：\(nextMode.menuLabel)", action: #selector(toggleMode), keyEquivalent: "")
        modeItem.target = self
        menu.addItem(modeItem)

        let awakeItem = NSMenuItem(title: "防止屏幕与系统休眠", action: #selector(toggleKeepAwake), keyEquivalent: "")
        awakeItem.target = self
        awakeItem.state = metrics.keepAwakeEnabled ? .on : .off
        menu.addItem(awakeItem)

        let vault = MenuBarVaultModule.shared
        if vault.isSupportedOnSystem {
            menu.addItem(.separator())
            if vault.activeHiddenCount > 0 {
                let revealItem = NSMenuItem(
                    title: vault.isTemporarilyRevealed ? "立即收回已隐藏图标" : "临时展开已隐藏图标 (12秒)",
                    action: #selector(toggleRevealHiddenIcons),
                    keyEquivalent: ""
                )
                revealItem.target = self
                menu.addItem(revealItem)

                let restoreItem = NSMenuItem(title: "恢复全部菜单栏图标", action: #selector(unhideAllIcons), keyEquivalent: "")
                restoreItem.target = self
                menu.addItem(restoreItem)
            } else {
                let hideAllItem = NSMenuItem(title: "一键隐藏其他菜单栏图标", action: #selector(hideAllOtherIcons), keyEquivalent: "")
                hideAllItem.target = self
                menu.addItem(hideAllItem)
            }
        }

        let mbItem = NSMenuItem(title: "打开系统菜单栏设置…", action: #selector(openMenuBarSettings), keyEquivalent: "")
        mbItem.target = self
        menu.addItem(mbItem)

        menu.addItem(.separator())

        let disableItem = NSMenuItem(title: "关闭本机状态模块", action: #selector(disableSelf), keyEquivalent: "")
        disableItem.target = self
        menu.addItem(disableItem)

        item.menu = menu
        sender.performClick(nil)
        item.menu = nil
    }

    @objc private func openMainWindow() { HKModuleManager.shared.onOpenMainWindow?() }
    @objc private func toggleMode() {
        let all = HKBarDisplayMode.allCases
        if let idx = all.firstIndex(of: metrics.displayMode) {
            metrics.displayMode = all[(idx + 1) % all.count]
        }
    }
    @objc private func toggleKeepAwake() {
        metrics.toggleKeepAwake()
    }
    @objc private func openMenuBarSettings() {
        if let url = URL(string: "x-apple.systempreferences:com.apple.ControlCenter-Settings.extension") {
            NSWorkspace.shared.open(url)
        }
    }
    @objc private func hideAllOtherIcons() {
        MenuBarVaultModule.shared.hideAllListedApps()
    }
    @objc private func toggleRevealHiddenIcons() {
        let v = MenuBarVaultModule.shared
        v.setTemporarilyRevealed(!v.isTemporarilyRevealed)
    }
    @objc private func unhideAllIcons() {
        MenuBarVaultModule.shared.unhideAll()
    }
    @objc private func disableSelf() {
        HKModuleManager.shared.setEnabled(id, false)
    }

    private func startEventMonitor() {
        stopEventMonitor()
        eventMonitor = NSEvent.addGlobalMonitorForEvents(matching: [.leftMouseDown, .rightMouseDown]) { [weak self] _ in
            if self?.popover?.isShown == true { self?.closePopover() }
        }
    }

    private func stopEventMonitor() {
        if let m = eventMonitor {
            NSEvent.removeMonitor(m)
            eventMonitor = nil
        }
    }
}

/// 超窄等宽双行网速绘制视图（无晃动、自适应深浅色菜单栏）
@objc(HKCompactStatusBarView)
final class HKCompactStatusBarView: NSView {
    private var upText = "0K"
    private var downText = "0K"
    private var upActive = false
    private var downActive = false
    private var rightBadge: String?
    private var rightHighlight = false
    private var statusDotColor: NSColor?

    private let upFont = NSFont.monospacedDigitSystemFont(ofSize: 8.5, weight: .medium)
    private let downFont = NSFont.monospacedDigitSystemFont(ofSize: 9.0, weight: .semibold)
    private let badgeFont = NSFont.monospacedDigitSystemFont(ofSize: 10.0, weight: .medium)

    override var isFlipped: Bool { true }
    override var allowsVibrancy: Bool { true }

    func update(upText: String, downText: String, upActive: Bool, downActive: Bool, rightBadge: String?, rightHighlight: Bool, statusDotColor: NSColor? = nil) {
        self.upText = upText
        self.downText = downText
        self.upActive = upActive
        self.downActive = downActive
        self.rightBadge = rightBadge
        self.rightHighlight = rightHighlight
        self.statusDotColor = statusDotColor
        needsDisplay = true
    }

    override func draw(_ dirtyRect: NSRect) {
        super.draw(dirtyRect)
        let baseColor = NSColor.labelColor
        let para = NSMutableParagraphStyle()
        para.alignment = .right
        para.lineBreakMode = .byClipping

        let hasBadge = rightBadge != nil
        let netWidth: CGFloat = hasBadge ? 46 : bounds.width - 4
        let upColor = baseColor.withAlphaComponent(upActive ? 0.68 : 0.40)
        let downColor = baseColor.withAlphaComponent(downActive ? 0.96 : 0.56)

        let topY = max((bounds.height - 19) / 2.0, 1.0)
        NSAttributedString(string: "↑" + upText, attributes: [
            .font: upFont, .foregroundColor: upColor, .paragraphStyle: para,
        ]).draw(in: NSRect(x: 1, y: topY, width: netWidth, height: 10))

        NSAttributedString(string: "↓" + downText, attributes: [
            .font: downFont, .foregroundColor: downColor, .paragraphStyle: para,
        ]).draw(in: NSRect(x: 1, y: topY + 9.2, width: netWidth, height: 10.5))

        if let badge = rightBadge {
            let sepX = netWidth + 4.5
            baseColor.withAlphaComponent(0.18).setFill()
            NSRect(x: sepX, y: (bounds.height - 11) / 2.0, width: 0.5, height: 11).fill()

            let badgePara = NSMutableParagraphStyle()
            badgePara.alignment = .right
            badgePara.lineBreakMode = .byClipping
            NSAttributedString(string: badge, attributes: [
                .font: badgeFont,
                .foregroundColor: baseColor.withAlphaComponent(rightHighlight ? 0.96 : 0.78),
                .paragraphStyle: badgePara,
            ]).draw(in: NSRect(x: sepX + 2, y: (bounds.height - 13) / 2.0, width: bounds.width - sepX - 4, height: 14))
        }

        // 防休眠（薄荷绿）或节点离线（低饱和红）时在右上角点亮一颗极克制的 3.5pt 微点
        if let dot = statusDotColor {
            dot.setFill()
            NSBezierPath(ovalIn: NSRect(x: bounds.width - 4.5, y: 2.5, width: 3.5, height: 3.5)).fill()
        }
    }
}

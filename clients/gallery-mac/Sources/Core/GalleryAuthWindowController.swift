import AppKit
import Foundation

/// 独立「看图」箱庭账号登录与会话状态窗口（暖黑 / 暖纸无框现代极简布局，支持 Passkey 与 Pocket ID OIDC，凭据存入 Keychain）。
@MainActor
final class GalleryAuthWindowController: NSWindowController, NSWindowDelegate {
    private let authManager: GalleryAuthManager
    var onAuthChanged: ((GalleryAuthStatus) -> Void)?

    private let rootView = NSView()
    private let badgeContainer = NSView()
    private let badgeIcon = NSImageView()
    private let titleLabel = NSTextField(labelWithString: "连接箱庭")
    private let statusLabel = NSTextField(wrappingLabelWithString: "")
    private let serverDivider = NSView()
    private let serverKeyLabel = NSTextField(labelWithString: "服务器")
    private let serverValueLabel = NSTextField(labelWithString: "")
    private let credentialHintLabel = NSTextField(wrappingLabelWithString: "")
    private let noticeLabel = NSTextField(wrappingLabelWithString: "")
    private let spinner = NSProgressIndicator()

    private lazy var passkeyButton = CapsuleActionButton(
        "通行密钥登录",
        symbol: "person.badge.key.fill",
        style: .primary,
        height: 36,
        fontSize: 13.5
    ) { [weak self] in self?.tapPasskey() }

    private lazy var oidcButton = CapsuleActionButton(
        "Pocket ID 登录",
        symbol: "globe",
        style: .secondary,
        height: 36,
        fontSize: 13.5
    ) { [weak self] in self?.tapOIDC() }

    private lazy var checkButton = CapsuleActionButton(
        "核对状态",
        style: .ghost,
        height: 28,
        fontSize: 12.5
    ) { [weak self] in self?.tapCheckStatus() }

    private lazy var signOutButton = CapsuleActionButton(
        "退出登录",
        style: .ghost,
        height: 28,
        fontSize: 12.5
    ) { [weak self] in self?.tapSignOut() }

    private lazy var closeButton = CapsuleActionButton(
        "关闭",
        style: .secondary,
        height: 28,
        fontSize: 12.5
    ) { [weak self] in self?.tapClose() }

    private var busy = false

    init(authManager: GalleryAuthManager) {
        self.authManager = authManager
        let panel = NSPanel(
            contentRect: NSRect(x: 0, y: 0, width: 424, height: 320),
            styleMask: [.titled, .closable, .fullSizeContentView],
            backing: .buffered,
            defer: false
        )
        panel.title = ""
        panel.titleVisibility = .hidden
        panel.titlebarAppearsTransparent = true
        panel.isMovableByWindowBackground = true
        panel.isReleasedWhenClosed = false
        panel.center()
        super.init(window: panel)
        panel.delegate = self
        buildUI(in: panel)
        applyTheme()
        refresh()
    }

    required init?(coder: NSCoder) { fatalError() }

    private func buildUI(in panel: NSPanel) {
        rootView.frame = panel.contentRect(forFrameRect: panel.frame)
        rootView.wantsLayer = true
        rootView.autoresizingMask = [.width, .height]
        panel.contentView = rootView

        badgeContainer.wantsLayer = true
        badgeContainer.layer?.cornerRadius = 14
        badgeContainer.layer?.cornerCurve = .continuous
        badgeContainer.translatesAutoresizingMaskIntoConstraints = false

        badgeIcon.imageScaling = .scaleProportionallyDown
        badgeIcon.translatesAutoresizingMaskIntoConstraints = false
        badgeContainer.addSubview(badgeIcon)

        titleLabel.font = .systemFont(ofSize: 18, weight: .semibold)
        titleLabel.translatesAutoresizingMaskIntoConstraints = false

        statusLabel.font = .systemFont(ofSize: 13, weight: .regular)
        statusLabel.translatesAutoresizingMaskIntoConstraints = false

        serverDivider.wantsLayer = true
        serverDivider.translatesAutoresizingMaskIntoConstraints = false

        serverKeyLabel.font = .systemFont(ofSize: 12, weight: .medium)
        serverKeyLabel.translatesAutoresizingMaskIntoConstraints = false

        serverValueLabel.font = .systemFont(ofSize: 12.5, weight: .regular)
        serverValueLabel.lineBreakMode = .byTruncatingMiddle
        serverValueLabel.alignment = .right
        serverValueLabel.translatesAutoresizingMaskIntoConstraints = false

        credentialHintLabel.font = .systemFont(ofSize: 12, weight: .regular)
        credentialHintLabel.translatesAutoresizingMaskIntoConstraints = false

        noticeLabel.font = .systemFont(ofSize: 12, weight: .medium)
        noticeLabel.translatesAutoresizingMaskIntoConstraints = false

        spinner.style = .spinning
        spinner.controlSize = .small
        spinner.isDisplayedWhenStopped = false
        spinner.translatesAutoresizingMaskIntoConstraints = false

        for btn in [passkeyButton, oidcButton, checkButton, signOutButton, closeButton] {
            btn.translatesAutoresizingMaskIntoConstraints = false
        }
        checkButton.horizontalPadding = 10
        signOutButton.horizontalPadding = 10
        closeButton.horizontalPadding = 14

        let headerTextStack = NSStackView(views: [titleLabel, statusLabel])
        headerTextStack.orientation = .vertical
        headerTextStack.alignment = .leading
        headerTextStack.spacing = 3
        headerTextStack.translatesAutoresizingMaskIntoConstraints = false

        let primaryRow = NSStackView(views: [passkeyButton, oidcButton])
        primaryRow.orientation = .horizontal
        primaryRow.distribution = .fillEqually
        primaryRow.spacing = 10
        primaryRow.translatesAutoresizingMaskIntoConstraints = false

        let footerSpacer = NSView()
        footerSpacer.setContentHuggingPriority(.defaultLow, for: .horizontal)

        let footerRow = NSStackView(views: [checkButton, signOutButton, spinner, footerSpacer, closeButton])
        footerRow.orientation = .horizontal
        footerRow.alignment = .centerY
        footerRow.spacing = 6
        footerRow.translatesAutoresizingMaskIntoConstraints = false

        let bottomDivider = NSView()
        bottomDivider.wantsLayer = true
        bottomDivider.translatesAutoresizingMaskIntoConstraints = false
        bottomDivider.identifier = NSUserInterfaceItemIdentifier("auth-bottom-divider")

        for v in [badgeContainer, headerTextStack, serverDivider, serverKeyLabel, serverValueLabel, credentialHintLabel, primaryRow, noticeLabel, bottomDivider, footerRow] as [NSView] {
            rootView.addSubview(v)
        }

        NSLayoutConstraint.activate([
            badgeContainer.topAnchor.constraint(equalTo: rootView.topAnchor, constant: 40),
            badgeContainer.leadingAnchor.constraint(equalTo: rootView.leadingAnchor, constant: 24),
            badgeContainer.widthAnchor.constraint(equalToConstant: 44),
            badgeContainer.heightAnchor.constraint(equalToConstant: 44),

            badgeIcon.centerXAnchor.constraint(equalTo: badgeContainer.centerXAnchor),
            badgeIcon.centerYAnchor.constraint(equalTo: badgeContainer.centerYAnchor),
            badgeIcon.widthAnchor.constraint(equalToConstant: 22),
            badgeIcon.heightAnchor.constraint(equalToConstant: 22),

            headerTextStack.leadingAnchor.constraint(equalTo: badgeContainer.trailingAnchor, constant: 14),
            headerTextStack.trailingAnchor.constraint(equalTo: rootView.trailingAnchor, constant: -24),
            headerTextStack.centerYAnchor.constraint(equalTo: badgeContainer.centerYAnchor),

            serverDivider.topAnchor.constraint(equalTo: badgeContainer.bottomAnchor, constant: 20),
            serverDivider.leadingAnchor.constraint(equalTo: rootView.leadingAnchor, constant: 24),
            serverDivider.trailingAnchor.constraint(equalTo: rootView.trailingAnchor, constant: -24),
            serverDivider.heightAnchor.constraint(equalToConstant: 0.5),

            serverKeyLabel.topAnchor.constraint(equalTo: serverDivider.bottomAnchor, constant: 14),
            serverKeyLabel.leadingAnchor.constraint(equalTo: rootView.leadingAnchor, constant: 24),

            serverValueLabel.centerYAnchor.constraint(equalTo: serverKeyLabel.centerYAnchor),
            serverValueLabel.leadingAnchor.constraint(greaterThanOrEqualTo: serverKeyLabel.trailingAnchor, constant: 12),
            serverValueLabel.trailingAnchor.constraint(equalTo: rootView.trailingAnchor, constant: -24),

            credentialHintLabel.topAnchor.constraint(equalTo: serverKeyLabel.bottomAnchor, constant: 6),
            credentialHintLabel.leadingAnchor.constraint(equalTo: rootView.leadingAnchor, constant: 24),
            credentialHintLabel.trailingAnchor.constraint(equalTo: rootView.trailingAnchor, constant: -24),

            primaryRow.topAnchor.constraint(equalTo: credentialHintLabel.bottomAnchor, constant: 20),
            primaryRow.leadingAnchor.constraint(equalTo: rootView.leadingAnchor, constant: 24),
            primaryRow.trailingAnchor.constraint(equalTo: rootView.trailingAnchor, constant: -24),
            primaryRow.heightAnchor.constraint(equalToConstant: 36),

            noticeLabel.topAnchor.constraint(equalTo: primaryRow.bottomAnchor, constant: 12),
            noticeLabel.leadingAnchor.constraint(equalTo: rootView.leadingAnchor, constant: 24),
            noticeLabel.trailingAnchor.constraint(equalTo: rootView.trailingAnchor, constant: -24),

            bottomDivider.topAnchor.constraint(greaterThanOrEqualTo: noticeLabel.bottomAnchor, constant: 14),
            bottomDivider.leadingAnchor.constraint(equalTo: rootView.leadingAnchor, constant: 24),
            bottomDivider.trailingAnchor.constraint(equalTo: rootView.trailingAnchor, constant: -24),
            bottomDivider.heightAnchor.constraint(equalToConstant: 0.5),

            footerRow.topAnchor.constraint(equalTo: bottomDivider.bottomAnchor, constant: 12),
            footerRow.leadingAnchor.constraint(equalTo: rootView.leadingAnchor, constant: 20),
            footerRow.trailingAnchor.constraint(equalTo: rootView.trailingAnchor, constant: -24),
            footerRow.bottomAnchor.constraint(equalTo: rootView.bottomAnchor, constant: -16),
        ])
    }

    func applyTheme() {
        window?.appearance = GalleryTheme.appearance
        window?.backgroundColor = GalleryTheme.ink
        rootView.layer?.backgroundColor = GalleryTheme.ink.cgColor
        badgeContainer.layer?.backgroundColor = GalleryTheme.chipFill.cgColor
        badgeContainer.layer?.borderColor = GalleryTheme.chipBorder.cgColor
        badgeContainer.layer?.borderWidth = 0.5
        titleLabel.textColor = GalleryTheme.textPrimary
        statusLabel.textColor = GalleryTheme.textSecondary
        serverDivider.layer?.backgroundColor = GalleryTheme.detailDivider.cgColor
        serverKeyLabel.textColor = GalleryTheme.textMuted
        serverValueLabel.textColor = GalleryTheme.textPrimary
        credentialHintLabel.textColor = GalleryTheme.textMuted
        noticeLabel.textColor = GalleryTheme.textSecondary
        spinner.appearance = GalleryTheme.appearance
        for v in rootView.subviews where v.identifier?.rawValue == "auth-bottom-divider" {
            v.layer?.backgroundColor = GalleryTheme.detailDivider.cgColor
        }
        updateBadgeSymbol()
        for b in [passkeyButton, oidcButton, checkButton, signOutButton, closeButton] {
            b.needsDisplay = true
        }
    }

    private func updateBadgeSymbol() {
        let authed = authManager.status.isAuthenticated
        let symbolName = authed ? "checkmark.shield.fill" : "person.crop.circle"
        badgeIcon.image = NSImage(systemSymbolName: symbolName, accessibilityDescription: nil)?
            .withSymbolConfiguration(.init(pointSize: 20, weight: .medium).applying(.init(paletteColors: [GalleryTheme.textPrimary])))
    }

    func refresh(notice: String? = nil) {
        let status = authManager.status
        let accountSuffix = authManager.accountDisplayName.map { " · \($0)" } ?? ""
        titleLabel.stringValue = status.isAuthenticated ? "已连接箱庭" : "登录箱庭"
        statusLabel.stringValue = "\(status.detailMessage)\(accountSuffix)"
        serverValueLabel.stringValue = authManager.baseURL.host ?? authManager.baseURL.absoluteString
        credentialHintLabel.stringValue = status.isAuthenticated
            ? "会话凭据已安全保存在本机钥匙串，跨应用自动同步。"
            : "选择通行密钥或 Pocket ID 登录，凭据保存在本机钥匙串。"
        if let notice {
            noticeLabel.stringValue = notice
        } else if !busy {
            noticeLabel.stringValue = ""
        }
        updateBadgeSymbol()
        updateControls()
    }

    private func setBusy(_ on: Bool, message: String? = nil) {
        busy = on
        if on { spinner.startAnimation(nil) } else { spinner.stopAnimation(nil) }
        if let message { noticeLabel.stringValue = message }
        updateControls()
    }

    private func updateControls() {
        let authed = authManager.status.isAuthenticated
        passkeyButton.isEnabled = !busy
        oidcButton.isEnabled = !busy
        checkButton.isEnabled = !busy
        signOutButton.isHidden = !authed
        signOutButton.isEnabled = !busy && authed
        closeButton.isEnabled = !busy
    }

    private func tapPasskey() {
        guard !busy else { return }
        setBusy(true, message: "正在呼出系统通行密钥验证…")
        Task { @MainActor [weak self] in
            guard let self else { return }
            do {
                try await self.authManager.signInWithPasskey()
                self.setBusy(false)
                self.refresh(notice: "通行密钥登录成功")
                self.onAuthChanged?(self.authManager.status)
                self.close()
            } catch {
                self.setBusy(false)
                let msg = (error as? GalleryError)?.message ?? error.localizedDescription
                self.refresh(notice: msg)
            }
        }
    }

    private func tapOIDC() {
        guard !busy else { return }
        setBusy(true, message: "正在打开 Pocket ID 登录…")
        Task { @MainActor [weak self] in
            guard let self else { return }
            do {
                try await self.authManager.signInWithOIDC()
                self.setBusy(false)
                self.refresh(notice: "Pocket ID 登录成功")
                self.onAuthChanged?(self.authManager.status)
                self.close()
            } catch {
                self.setBusy(false)
                let msg = (error as? GalleryError)?.message ?? error.localizedDescription
                self.refresh(notice: msg)
            }
        }
    }

    private func tapCheckStatus() {
        guard !busy else { return }
        setBusy(true, message: "正在核对会话状态…")
        Task { @MainActor [weak self] in
            guard let self else { return }
            let next = await self.authManager.restoreSession()
            self.setBusy(false)
            self.refresh(notice: next.isAuthenticated ? "会话有效" : "当前未登录")
            self.onAuthChanged?(next)
        }
    }

    private func tapSignOut() {
        guard !busy else { return }
        setBusy(true, message: "正在退出登录并清理本地凭据…")
        Task { @MainActor [weak self] in
            guard let self else { return }
            await self.authManager.signOut()
            self.setBusy(false)
            self.refresh(notice: "已退出登录")
            self.onAuthChanged?(self.authManager.status)
        }
    }

    private func tapClose() {
        close()
    }
}

import AppKit
import SwiftUI

struct LoginView: View {
    @Environment(MailStore.self) private var store
    @State private var showServerConfig = false
    @State private var serverInput = ""

    var body: some View {
        ZStack {
            MailTheme.canvas.ignoresSafeArea()

            VStack(spacing: 28) {
                VStack(spacing: 14) {
                    if let icon = NSApp.applicationIconImage {
                        Image(nsImage: icon)
                            .resizable()
                            .aspectRatio(contentMode: .fit)
                            .frame(width: 82, height: 82)
                            .shadow(color: .black.opacity(0.16), radius: 14, y: 6)
                    } else {
                        RoundedRectangle(cornerRadius: 18, style: .continuous)
                            .fill(MailTheme.primaryButtonBg)
                            .frame(width: 76, height: 76)
                            .overlay(
                                Image(systemName: "envelope.fill")
                                    .font(.system(size: 32))
                                    .foregroundStyle(MailTheme.primaryButtonFg)
                            )
                    }

                    Text("信箱")
                        .font(.system(size: 26, weight: .semibold))
                        .tracking(-0.45)
                        .foregroundStyle(MailTheme.inkPrimary)

                    Text("聚合你的所有邮箱 · 智能分流与安全阅读")
                        .font(.system(size: 13))
                        .foregroundStyle(MailTheme.inkSecondary)
                }

                VStack(spacing: 10) {
                    Button {
                        Task { await store.signInWithPasskey() }
                    } label: {
                        HStack(spacing: 8) {
                            if store.authBusy {
                                ProgressView().controlSize(.mini)
                            } else {
                                Image(systemName: "person.badge.key.fill")
                            }
                            Text("使用通行密钥登录")
                        }
                    }
                    .buttonStyle(MailPrimaryButtonStyle(size: .large, fullWidth: true))
                    .disabled(store.authBusy)

                    Button {
                        Task { await store.signInWithOIDC() }
                    } label: {
                        HStack(spacing: 8) {
                            Image(systemName: "key.horizontal.fill")
                            Text("使用 Pocket ID 登录")
                        }
                    }
                    .buttonStyle(MailCapsuleButtonStyle(size: .large, fullWidth: true))
                    .disabled(store.authBusy)
                }
                .frame(width: 280)

                if let err = store.authError, !err.isEmpty {
                    HStack(spacing: 8) {
                        Rectangle().fill(MailTheme.danger).frame(width: 2.5)
                        Text(err)
                            .font(.system(size: 12))
                            .foregroundStyle(MailTheme.danger)
                            .multilineTextAlignment(.leading)
                    }
                    .frame(maxWidth: 320, alignment: .leading)
                }

                VStack(spacing: 10) {
                    Button {
                        withAnimation(.easeOut(duration: 0.16)) {
                            showServerConfig.toggle()
                            serverInput = store.auth.baseURL.absoluteString
                        }
                    } label: {
                        HStack(spacing: 5) {
                            Image(systemName: "server.rack")
                                .font(.system(size: 10.5))
                            Text(store.auth.baseURL.host ?? store.auth.baseURL.absoluteString)
                                .font(.system(size: 11.5).monospacedDigit())
                            Image(systemName: showServerConfig ? "chevron.up" : "chevron.down")
                                .font(.system(size: 8.5))
                        }
                        .foregroundStyle(MailTheme.inkMuted)
                    }
                    .buttonStyle(.plain)

                    if showServerConfig {
                        HStack(spacing: 6) {
                            TextField("https://hakoniwa.example.com", text: $serverInput)
                                .textFieldStyle(.plain)
                                .font(.system(size: 12).monospaced())
                                .foregroundStyle(MailTheme.inkPrimary)
                                .padding(.horizontal, 10)
                                .padding(.vertical, 6)
                                .background(MailTheme.elevatedSurface, in: RoundedRectangle(cornerRadius: 7, style: .continuous))
                                .overlay(
                                    RoundedRectangle(cornerRadius: 7, style: .continuous)
                                        .strokeBorder(MailTheme.hairline, lineWidth: 0.5)
                                )
                                .onSubmit {
                                    Task { await store.updateServerURL(serverInput) }
                                }
                            Button("保存") {
                                Task { await store.updateServerURL(serverInput) }
                            }
                            .buttonStyle(MailPrimaryButtonStyle(size: .compact))
                        }
                        .frame(width: 300)
                    }
                }
                .padding(.top, 2)
            }
            .padding(40)
        }
    }
}

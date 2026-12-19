import SwiftUI

struct LoginView: View {
    @Environment(CinemaStore.self) private var store

    @State private var serverInput = ""
    @State private var apiKeyInput = ""
    @State private var showKeyMode = false

    var body: some View {
        ZStack {
            CinemaTheme.canvas.ignoresSafeArea()

            // 登录页顶部透明拖动区，确保 .hiddenTitleBar 下可正常拖动/双击缩放窗口
            VStack {
                WindowDragSpacer()
                    .frame(maxWidth: .infinity, maxHeight: 44)
                Spacer()
            }
            .ignoresSafeArea(edges: .top)

            // 极克制的顶部暗暖光晕
            RadialGradient(
                colors: [CinemaTheme.amber.opacity(0.11), .clear],
                center: .top,
                startRadius: 20,
                endRadius: 520
            )
            .ignoresSafeArea()

            VStack(spacing: 28) {
                VStack(spacing: 14) {
                    if let appIcon = NSApp.applicationIconImage {
                        Image(nsImage: appIcon)
                            .resizable()
                            .aspectRatio(contentMode: .fit)
                            .frame(width: 78, height: 78)
                            .shadow(color: CinemaTheme.amber.opacity(0.24), radius: 22, y: 6)
                    } else {
                        Image(systemName: "film.stack")
                            .font(.system(size: 44, weight: .light))
                            .foregroundStyle(CinemaTheme.primary)
                    }

                    Text("影厅")
                        .font(.system(size: 32, weight: .bold))
                        .tracking(-0.7)
                        .foregroundStyle(CinemaTheme.primary)

                    Text("连接你的箱庭影视库 · 高画质原盘、超分与弹幕")
                        .font(.system(size: 13.5))
                        .foregroundStyle(CinemaTheme.secondary)
                }

                VStack(spacing: 16) {
                    VStack(alignment: .leading, spacing: 6) {
                        Text("箱庭地址")
                            .font(.system(size: 11.5, weight: .medium))
                            .foregroundStyle(CinemaTheme.secondary)
                        TextField("https://hakoniwa.example.com", text: $serverInput)
                            .textFieldStyle(.plain)
                            .font(.system(size: 13.5, design: .monospaced))
                            .padding(.horizontal, 14)
                            .padding(.vertical, 10)
                            .background(CinemaTheme.surface, in: RoundedRectangle(cornerRadius: 10, style: .continuous))
                            .overlay(
                                RoundedRectangle(cornerRadius: 10, style: .continuous)
                                    .strokeBorder(CinemaTheme.hairline, lineWidth: 1)
                            )
                            .onSubmit {
                                if !showKeyMode {
                                    Task { await store.signInWithPasskey(server: serverInput) }
                                }
                            }
                    }

                    if showKeyMode {
                        VStack(alignment: .leading, spacing: 6) {
                            Text("访问密钥（API Key）")
                                .font(.system(size: 11.5, weight: .medium))
                                .foregroundStyle(CinemaTheme.secondary)
                            SecureField("粘贴箱庭 API Key", text: $apiKeyInput)
                                .textFieldStyle(.plain)
                                .font(.system(size: 13.5, design: .monospaced))
                                .padding(.horizontal, 14)
                                .padding(.vertical, 10)
                                .background(CinemaTheme.surface, in: RoundedRectangle(cornerRadius: 10, style: .continuous))
                                .overlay(
                                    RoundedRectangle(cornerRadius: 10, style: .continuous)
                                        .strokeBorder(CinemaTheme.hairline, lineWidth: 1)
                                )
                                .onSubmit {
                                    Task { await store.signInWithKey(server: serverInput, apiKey: apiKeyInput) }
                                }
                        }
                    }

                    if let err = store.authError, !err.isEmpty {
                        Text(err)
                            .font(.system(size: 12.5))
                            .foregroundStyle(CinemaTheme.danger)
                            .frame(maxWidth: .infinity, alignment: .leading)
                    }

                    if store.client != nil && store.authError != nil && !store.isAuthenticating {
                        Button {
                            Task { await store.restoreSessionIfPossible() }
                        } label: {
                            HStack(spacing: 8) {
                                Image(systemName: "arrow.clockwise")
                                Text("重试恢复连接")
                                    .font(.system(size: 13.5, weight: .semibold))
                            }
                            .foregroundStyle(CinemaTheme.primary)
                            .frame(maxWidth: .infinity)
                            .frame(height: 38)
                            .cinemaNavGlassCapsule(interactive: true)
                        }
                        .buttonStyle(.plain)
                    }

                    if !showKeyMode {
                        Button {
                            Task { await store.signInWithPasskey(server: serverInput) }
                        } label: {
                            HStack(spacing: 8) {
                                if store.isAuthenticating {
                                    ProgressView()
                                        .controlSize(.small)
                                } else {
                                    Image(systemName: "touchid")
                                }
                                Text(store.isAuthenticating ? "正在验证…" : "用通行密钥登录")
                                    .font(.system(size: 14, weight: .semibold))
                            }
                            .foregroundStyle(Color.black.opacity(0.92))
                            .frame(maxWidth: .infinity)
                            .frame(height: 42)
                            .background(CinemaTheme.primary, in: Capsule())
                        }
                        .buttonStyle(.plain)
                        .disabled(store.isAuthenticating)
                    } else {
                        Button {
                            Task { await store.signInWithKey(server: serverInput, apiKey: apiKeyInput) }
                        } label: {
                            HStack(spacing: 8) {
                                if store.isAuthenticating {
                                    ProgressView()
                                        .controlSize(.small)
                                } else {
                                    Image(systemName: "key.fill")
                                }
                                Text(store.isAuthenticating ? "正在连接…" : "使用密钥连接")
                                    .font(.system(size: 14, weight: .semibold))
                            }
                            .foregroundStyle(Color.black.opacity(0.92))
                            .frame(maxWidth: .infinity)
                            .frame(height: 42)
                            .background(CinemaTheme.primary, in: Capsule())
                        }
                        .buttonStyle(.plain)
                        .disabled(store.isAuthenticating)
                    }

                    Button {
                        withAnimation(.snappy(duration: 0.22)) {
                            showKeyMode.toggle()
                            store.authError = nil
                        }
                    } label: {
                        Text(showKeyMode ? "改用 Touch ID 通行密钥登录" : "改用 API Key 连接")
                            .font(.system(size: 12.5))
                            .foregroundStyle(CinemaTheme.secondary)
                    }
                    .buttonStyle(.plain)
                    .padding(.top, 2)
                }
                .frame(width: 360)
            }
            .padding(40)
        }
        .onAppear {
            serverInput = store.serverURL
        }
    }
}

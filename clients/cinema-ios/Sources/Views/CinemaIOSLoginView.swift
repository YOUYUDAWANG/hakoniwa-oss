import SwiftUI

struct CinemaIOSLoginView: View {
    @Environment(CinemaStore.self) private var store
    @State private var serverInput = ""
    @State private var apiKeyInput = ""
    @State private var showKeyMode = false

    var body: some View {
        ZStack {
            CinemaIOSTheme.canvas.ignoresSafeArea()
            RadialGradient(
                colors: [CinemaIOSTheme.amber.opacity(0.16), .clear],
                center: .top,
                startRadius: 16,
                endRadius: 420
            )
            .ignoresSafeArea()

            ScrollView {
                VStack(spacing: 28) {
                    Spacer(minLength: 48)

                    VStack(spacing: 12) {
                        ZStack {
                            RoundedRectangle(cornerRadius: 22, style: .continuous)
                                .fill(
                                    LinearGradient(
                                        colors: [CinemaIOSTheme.amberGlow, CinemaIOSTheme.amber],
                                        startPoint: .topLeading,
                                        endPoint: .bottomTrailing
                                    )
                                )
                                .frame(width: 76, height: 76)
                                .shadow(color: CinemaIOSTheme.amber.opacity(0.32), radius: 22, y: 8)
                            Image(systemName: "film.stack.fill")
                                .font(.system(size: 32, weight: .semibold))
                                .foregroundStyle(.white)
                        }

                        Text("影厅")
                            .font(.system(size: 34, weight: .bold))
                            .tracking(-0.8)
                            .foregroundStyle(CinemaIOSTheme.primary)

                        Text("私人影视库 · HDR · 弹幕 · 随身畅看")
                            .font(.system(size: 13.5))
                            .foregroundStyle(CinemaIOSTheme.secondary)
                    }

                    VStack(spacing: 14) {
                        VStack(alignment: .leading, spacing: 6) {
                            Text("箱庭地址")
                                .font(.system(size: 12, weight: .medium))
                                .foregroundStyle(CinemaIOSTheme.secondary)
                            TextField("https://hakoniwa.example.com", text: $serverInput)
                                .textInputAutocapitalization(.never)
                                .autocorrectionDisabled()
                                .keyboardType(.URL)
                                .font(.system(size: 14, design: .monospaced))
                                .padding(.horizontal, 14)
                                .padding(.vertical, 12)
                                .background(CinemaIOSTheme.surface, in: RoundedRectangle(cornerRadius: 12, style: .continuous))
                                .overlay(
                                    RoundedRectangle(cornerRadius: 12, style: .continuous)
                                        .strokeBorder(CinemaIOSTheme.hairline, lineWidth: 1)
                                )
                        }

                        if showKeyMode {
                            VStack(alignment: .leading, spacing: 6) {
                                Text("访问密钥（API Key）")
                                    .font(.system(size: 12, weight: .medium))
                                    .foregroundStyle(CinemaIOSTheme.secondary)
                                SecureField("粘贴箱庭 API Key", text: $apiKeyInput)
                                    .textInputAutocapitalization(.never)
                                    .autocorrectionDisabled()
                                    .font(.system(size: 14, design: .monospaced))
                                    .padding(.horizontal, 14)
                                    .padding(.vertical, 12)
                                    .background(CinemaIOSTheme.surface, in: RoundedRectangle(cornerRadius: 12, style: .continuous))
                                    .overlay(
                                        RoundedRectangle(cornerRadius: 12, style: .continuous)
                                            .strokeBorder(CinemaIOSTheme.hairline, lineWidth: 1)
                                    )
                            }
                        }

                        if let err = store.authError, !err.isEmpty {
                            Text(err)
                                .font(.system(size: 12.5))
                                .foregroundStyle(CinemaIOSTheme.danger)
                                .frame(maxWidth: .infinity, alignment: .leading)
                        }

                        if store.client != nil && store.authError != nil && !store.isAuthenticating {
                            Button {
                                Task { await store.restoreSessionIfPossible() }
                            } label: {
                                Label("重试恢复连接", systemImage: "arrow.clockwise")
                                    .font(.system(size: 15, weight: .semibold))
                                    .foregroundStyle(CinemaIOSTheme.primary)
                                    .frame(maxWidth: .infinity)
                                    .frame(height: 46)
                                    .cinemaGlassCapsule(interactive: true)
                            }
                        }

                        Button {
                            Task {
                                if showKeyMode {
                                    await store.signInWithKey(server: serverInput, apiKey: apiKeyInput)
                                } else {
                                    await store.signInWithPasskey(server: serverInput)
                                }
                            }
                        } label: {
                            HStack(spacing: 8) {
                                if store.isAuthenticating {
                                    ProgressView().tint(.black)
                                } else {
                                    Image(systemName: showKeyMode ? "key.fill" : "faceid")
                                }
                                Text(store.isAuthenticating
                                     ? "正在验证…"
                                     : (showKeyMode ? "使用密钥连接" : "用通行密钥登录"))
                                    .font(.system(size: 15.5, weight: .semibold))
                            }
                            .foregroundStyle(Color.black.opacity(0.92))
                            .frame(maxWidth: .infinity)
                            .frame(height: 50)
                            .background(CinemaIOSTheme.primary, in: Capsule())
                        }
                        .disabled(store.isAuthenticating)
                        .padding(.top, 4)

                        Button {
                            withAnimation(.snappy(duration: 0.22)) {
                                showKeyMode.toggle()
                                store.authError = nil
                            }
                        } label: {
                            Text(showKeyMode ? "改用 Face ID 通行密钥登录" : "改用 API Key 连接")
                                .font(.system(size: 13))
                                .foregroundStyle(CinemaIOSTheme.secondary)
                                .padding(.vertical, 6)
                        }
                    }
                    .padding(.horizontal, 24)

                    Spacer(minLength: 32)
                }
            }
            .scrollDismissesKeyboard(.interactively)
        }
        .onAppear {
            serverInput = store.serverURL
        }
    }
}

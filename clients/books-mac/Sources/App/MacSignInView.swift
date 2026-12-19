import SwiftUI

struct MacSignInView: View {
    @Environment(ShuxiModel.self) private var life
    @Environment(\.dismiss) private var dismiss
    @State private var server = ""
    @State private var apiKey = ""
    @State private var showingManual = false

    var body: some View {
        ZStack {
            MacShuxiTheme.canvas.ignoresSafeArea()
            VStack(spacing: 0) {
                Spacer()
                VStack(alignment: .leading, spacing: 24) {
                    HStack(spacing: 14) {
                        Image(systemName: "books.vertical")
                            .font(.system(size: 34, weight: .light))
                            .foregroundStyle(MacShuxiTheme.label)
                        VStack(alignment: .leading, spacing: 4) {
                            Text("书箱")
                                .font(.system(size: 30, weight: .semibold))
                                .tracking(-0.5)
                                .foregroundStyle(MacShuxiTheme.label)
                            Text("读与听合一的箱庭私人书房。")
                                .font(.system(size: 14))
                                .foregroundStyle(MacShuxiTheme.labelSecondary)
                        }
                    }

                    if let error = life.error, !error.isEmpty {
                        Text(error)
                            .font(.system(size: 13))
                            .foregroundStyle(MacShuxiTheme.rose)
                            .fixedSize(horizontal: false, vertical: true)
                    }

                    HStack(spacing: 12) {
                        Button {
                            if !server.isEmpty, server != life.configuredServer {
                                life.configure(server: server)
                            }
                            Task { await life.signInWithPasskey() }
                        } label: {
                            HStack(spacing: 8) {
                                if life.signingIn { ProgressView().controlSize(.small) }
                                Text(life.signingIn ? "正在验证通行密钥…" : "使用通行密钥登录")
                                    .font(.system(size: 14, weight: .semibold))
                            }
                            .foregroundStyle(MacShuxiTheme.primaryButtonFg)
                            .frame(maxWidth: .infinity)
                            .frame(height: 40)
                            .background(MacShuxiTheme.primaryButtonBg, in: Capsule())
                        }
                        .buttonStyle(MacShuxiPressStyle())
                        .disabled(life.signingIn)

                        Button {
                            withAnimation(.easeOut(duration: 0.16)) {
                                if server.isEmpty { server = life.configuredServer }
                                showingManual.toggle()
                            }
                        } label: {
                            Text(showingManual ? "收起" : "其他方式")
                                .font(.system(size: 13.5, weight: .medium))
                                .foregroundStyle(MacShuxiTheme.label)
                                .padding(.horizontal, 16)
                                .frame(height: 40)
                                .background(MacShuxiTheme.surfaceSubtle, in: Capsule())
                        }
                        .buttonStyle(MacShuxiPressStyle())
                    }

                    if showingManual {
                        VStack(alignment: .leading, spacing: 12) {
                            Rectangle().fill(MacShuxiTheme.hairline).frame(height: 0.5)
                            VStack(alignment: .leading, spacing: 6) {
                                Text("服务器地址")
                                    .font(.system(size: 11.5, weight: .medium))
                                    .foregroundStyle(MacShuxiTheme.labelSecondary)
                                TextField("服务器地址", text: $server)
                                    .textFieldStyle(.plain)
                                    .font(.system(size: 13))
                                    .disableAutocorrection(true)
                                    .padding(.horizontal, 12)
                                    .frame(height: 36)
                                    .background(MacShuxiTheme.surfaceSubtle, in: RoundedRectangle(cornerRadius: 10, style: .continuous))
                            }
                            VStack(alignment: .leading, spacing: 6) {
                                Text("访问密钥")
                                    .font(.system(size: 11.5, weight: .medium))
                                    .foregroundStyle(MacShuxiTheme.labelSecondary)
                                SecureField("输入箱庭访问密钥", text: $apiKey)
                                    .textFieldStyle(.plain)
                                    .font(.system(size: 13))
                                    .padding(.horizontal, 12)
                                    .frame(height: 36)
                                    .background(MacShuxiTheme.surfaceSubtle, in: RoundedRectangle(cornerRadius: 10, style: .continuous))
                            }
                            Button {
                                Task {
                                    await life.signInWithAPIKey(
                                        server: server.isEmpty ? life.configuredServer : server,
                                        apiKey: apiKey
                                    )
                                }
                            } label: {
                                Text("连接并登录")
                                    .font(.system(size: 13, weight: .semibold))
                                    .foregroundStyle(MacShuxiTheme.primaryButtonFg)
                                    .padding(.horizontal, 18)
                                    .frame(height: 34)
                                    .background(MacShuxiTheme.primaryButtonBg, in: Capsule())
                            }
                            .buttonStyle(MacShuxiPressStyle())
                            .disabled(apiKey.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty || life.signingIn)
                        }
                        .transition(.opacity.combined(with: .move(edge: .top)))
                    }

                    HStack {
                        Text("书架、进度与笔记在你的设备间保持同步。")
                            .font(.system(size: 12))
                            .foregroundStyle(MacShuxiTheme.labelTertiary)
                        Spacer()
                        if life.canEnterApp {
                            Button("稍后") { dismiss() }
                                .buttonStyle(.plain)
                                .foregroundStyle(MacShuxiTheme.labelSecondary)
                        }
                    }
                }
                .frame(width: 400)
                Spacer()
            }
        }
        .onAppear { server = life.configuredServer }
    }
}

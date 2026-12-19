import AppKit
import Observation
import SwiftUI

/// 右侧「问虹夏」光学玻璃共赏侧栏：
/// - 真正通透 `.ultraThinMaterial` 光学玻璃，悬停于顶栏下方不遮挡主导航；
/// - 去笨重传统聊天气泡盒，采用无框编辑排版 + 轻细线分隔，直连箱庭 `/api/chat/threads` 主对话。
struct CinemaNijikaView: View {
    @Environment(CinemaStore.self) private var store
    @Environment(\.openURL) private var openURL
    @State private var autoFollowStream = true
    @State private var visibleLimit = 20

    private var chat: CinemaNijikaChat { store.nijikaChat }
    private var ctx: CinemaNijikaContext { store.effectiveNijikaContext }

    private var quickPrompts: [String] {
        if !ctx.title.isEmpty && ctx.title != "影厅" {
            return ["聊聊《\(ctx.title)》值得看吗", "梳理下人物与看点", "推荐类似氛围的作品"]
        }
        return ["今晚看哪部比较合适？", "帮我找一部高分好片", "片库最近新入了什么？"]
    }

    var body: some View {
        VStack(spacing: 0) {
            // 抽屉顶栏
            HStack(spacing: 10) {
                VStack(alignment: .leading, spacing: 2) {
                    Text("问虹夏")
                        .font(.system(size: 14, weight: .semibold))
                        .foregroundStyle(CinemaTheme.primary)
                    if !ctx.title.isEmpty {
                        Text(ctx.subtitle.isEmpty ? ctx.title : "\(ctx.title) · \(ctx.subtitle)")
                            .font(.system(size: 11))
                            .foregroundStyle(CinemaTheme.tertiary)
                            .lineLimit(1)
                    }
                }
                Spacer()
                if let url = chat.handoffURL {
                    Button {
                        openURL(url)
                    } label: {
                        Image(systemName: "arrow.up.right.square")
                            .font(.system(size: 13))
                            .foregroundStyle(CinemaTheme.secondary)
                            .frame(width: 26, height: 26)
                            .contentShape(Circle())
                    }
                    .buttonStyle(CinemaTactileButtonStyle())
                    .help("在箱庭中打开完整对话")
                }
                Button {
                    withAnimation(.easeOut(duration: 0.18)) {
                        store.showNijikaDrawer = false
                    }
                } label: {
                    Image(systemName: "xmark")
                        .font(.system(size: 11.5, weight: .semibold))
                        .foregroundStyle(CinemaTheme.secondary)
                        .frame(width: 26, height: 26)
                        .background(Color.white.opacity(0.08), in: Circle())
                }
                .buttonStyle(CinemaTactileButtonStyle())
                .help("收起（Esc）")
            }
            .padding(.horizontal, 16)
            .frame(height: 50)

            Divider().overlay(CinemaTheme.hairline)

            // 无框编辑消息流
            ScrollViewReader { proxy in
                ScrollView {
                    LazyVStack(alignment: .leading, spacing: 16) {
                        if !ctx.summary.isEmpty {
                            VStack(alignment: .leading, spacing: 4) {
                                Text("当前上下文")
                                    .font(.system(size: 10.5, weight: .semibold))
                                    .foregroundStyle(CinemaTheme.tertiary)
                                Text(ctx.summary)
                                    .font(.system(size: 12))
                                    .lineSpacing(3)
                                    .foregroundStyle(CinemaTheme.secondary)
                                    .lineLimit(3)
                            }
                            .padding(.leading, 10)
                            .overlay(alignment: .leading) {
                                Capsule()
                                    .fill(CinemaTheme.primary.opacity(0.28))
                                    .frame(width: 2)
                            }
                        }

                        if chat.loading && chat.messages.isEmpty && chat.streamingText.isEmpty {
                            HStack(spacing: 8) {
                                ProgressView().controlSize(.small)
                                Text("正在载入对话…")
                                    .font(.system(size: 12.5))
                                    .foregroundStyle(CinemaTheme.secondary)
                            }
                            .padding(.vertical, 14)
                        } else if chat.messages.isEmpty && !chat.loading && chat.streamingText.isEmpty {
                            Text("和虹夏聊聊正在看的片子、问台词，或者让她帮你找片入库。")
                                .font(.system(size: 12.5))
                                .lineSpacing(3.5)
                                .foregroundStyle(CinemaTheme.secondary)
                                .padding(.vertical, 6)
                        }

                        if chat.messages.count > visibleLimit {
                            HStack {
                                Spacer()
                                Button("加载更早的消息（共 \(chat.messages.count) 条）") {
                                    visibleLimit += 20
                                }
                                .font(.system(size: 11.5, weight: .medium))
                                .foregroundStyle(CinemaTheme.secondary)
                                .padding(.horizontal, 12)
                                .padding(.vertical, 5)
                                .background(Color.white.opacity(0.07), in: Capsule())
                                .buttonStyle(CinemaTactileButtonStyle())
                                Spacer()
                            }
                        } else if chat.canLoadMoreHistory {
                            HStack {
                                Spacer()
                                Button(chat.loading ? "读取中…" : "拉取更早记录") {
                                    visibleLimit += 30
                                    Task { await chat.loadMoreHistory() }
                                }
                                .font(.system(size: 11.5, weight: .medium))
                                .foregroundStyle(CinemaTheme.secondary)
                                .padding(.horizontal, 12)
                                .padding(.vertical, 5)
                                .background(Color.white.opacity(0.07), in: Capsule())
                                .buttonStyle(CinemaTactileButtonStyle())
                                .disabled(chat.loading)
                                Spacer()
                            }
                        }

                        ForEach(chat.messages.suffix(visibleLimit)) { msg in
                            let text = msg.plainText
                            if !text.isEmpty {
                                messageEntry(role: msg.role, text: text, pending: false)
                                    .id(msg.id)
                            }
                        }

                        if !chat.streamingText.isEmpty {
                            messageEntry(role: "assistant", text: chat.streamingText, pending: true)
                                .id("streaming")
                        }

                        if let err = chat.streamError {
                            VStack(alignment: .leading, spacing: 6) {
                                Text(err).font(.system(size: 12)).foregroundStyle(CinemaTheme.danger)
                                Button("刷新对话") { Task { await chat.refresh() } }
                                    .font(.system(size: 12, weight: .medium))
                                    .foregroundStyle(CinemaTheme.primary)
                                    .buttonStyle(.plain)
                            }
                        }
                    }
                    .padding(16)
                }
                .onScrollGeometryChange(for: Bool.self) { geo in
                    let maxOffset = max(0, geo.contentSize.height - geo.containerSize.height)
                    return (maxOffset - geo.contentOffset.y) < 72
                } action: { _, nearBottom in
                    autoFollowStream = nearBottom
                }
                .onChange(of: chat.streamingText) { _, _ in
                    if autoFollowStream {
                        proxy.scrollTo("streaming", anchor: .bottom)
                    }
                }
                .onChange(of: chat.messages.count) { _, _ in
                    if autoFollowStream, let last = chat.messages.last?.id {
                        proxy.scrollTo(last, anchor: .bottom)
                    }
                }
            }

            Divider().overlay(CinemaTheme.hairline)

            // 轻量快捷提问胶囊
            if !chat.sending {
                ScrollView(.horizontal, showsIndicators: false) {
                    HStack(spacing: 6) {
                        ForEach(quickPrompts, id: \.self) { prompt in
                            Button(prompt) {
                                autoFollowStream = true
                                chat.inputText = prompt
                                store.nijikaContext.prefill = ""
                                chat.send(context: ctx)
                            }
                            .font(.system(size: 11.5, weight: .medium))
                            .foregroundStyle(CinemaTheme.secondary)
                            .padding(.horizontal, 10)
                            .padding(.vertical, 5)
                            .background(Color.white.opacity(0.07), in: Capsule())
                            .buttonStyle(CinemaTactileButtonStyle())
                        }
                    }
                    .padding(.horizontal, 12)
                    .padding(.top, 9)
                }
            }

            // 输入条
            HStack(alignment: .bottom, spacing: 8) {
                TextField("和虹夏说点什么…", text: Bindable(chat).inputText, axis: .vertical)
                    .textFieldStyle(.plain)
                    .lineLimit(1...5)
                    .font(.system(size: 13))
                    .padding(.horizontal, 12)
                    .padding(.vertical, 8)
                    .background(Color.white.opacity(0.08), in: RoundedRectangle(cornerRadius: 12, style: .continuous))
                    .overlay(
                        RoundedRectangle(cornerRadius: 12, style: .continuous)
                            .strokeBorder(CinemaTheme.hairline, lineWidth: 0.6)
                    )
                    .onSubmit {
                        autoFollowStream = true
                        store.nijikaContext.prefill = ""
                        chat.send(context: ctx)
                    }

                if chat.sending {
                    Button {
                        chat.stopStreaming()
                    } label: {
                        Image(systemName: "stop.fill")
                            .font(.system(size: 11, weight: .semibold))
                            .foregroundStyle(.white)
                            .frame(width: 30, height: 30)
                            .background(CinemaTheme.danger.opacity(0.86), in: Circle())
                    }
                    .buttonStyle(CinemaTactileButtonStyle())
                    .help("停止生成")
                } else {
                    let isEmpty = chat.inputText.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
                    Button {
                        autoFollowStream = true
                        store.nijikaContext.prefill = ""
                        chat.send(context: ctx)
                    } label: {
                        Image(systemName: "arrow.up")
                            .font(.system(size: 13, weight: .semibold))
                            .foregroundStyle(isEmpty ? CinemaTheme.tertiary : Color.black.opacity(0.92))
                            .frame(width: 30, height: 30)
                            .background(
                                isEmpty ? Color.white.opacity(0.10) : CinemaTheme.primary,
                                in: Circle()
                            )
                    }
                    .buttonStyle(CinemaTactileButtonStyle())
                    .disabled(isEmpty)
                }
            }
            .padding(12)
        }
        .background {
            ZStack {
                Rectangle().fill(.ultraThinMaterial)
                CinemaTheme.canvas.opacity(0.46)
            }
        }
        .overlay(
            RoundedRectangle(cornerRadius: 16, style: .continuous)
                .strokeBorder(Color.white.opacity(0.14), lineWidth: 0.7)
        )
        .shadow(color: .black.opacity(0.48), radius: 28, x: -4, y: 8)
        .task(id: store.authEpoch) {
            guard let client = store.client else { return }
            let epoch = store.authEpoch
            chat.bind(client: client) {
                store.authEpoch == epoch && store.client === client
            }
            await chat.refresh()
        }
        .onChange(of: ctx.prefill) { _, newValue in
            if !newValue.isEmpty {
                chat.inputText = newValue
                store.nijikaContext.prefill = ""
            }
        }
        .onAppear {
            if !ctx.prefill.isEmpty {
                if chat.inputText.isEmpty {
                    chat.inputText = ctx.prefill
                }
                store.nijikaContext.prefill = ""
            }
        }
    }

    /// 无框编辑风消息条目：去传统沉重聊天气泡盒，以层级排版与微细线区分我与虹夏。
    private func messageEntry(role: String, text: String, pending: Bool) -> some View {
        let isUser = role == "user"
        let actions = CinemaDeepLinkAction.extract(from: text)
        let displayText = CinemaDeepLinkAction.stripMarkdown(from: text) + (pending ? " …" : "")
        return VStack(alignment: .leading, spacing: 5) {
            Text(isUser ? "我" : "虹夏")
                .font(.system(size: 10.5, weight: .semibold))
                .foregroundStyle(isUser ? CinemaTheme.tertiary : CinemaTheme.secondary)

            Group {
                if let attr = try? AttributedString(markdown: displayText, options: .init(interpretedSyntax: .inlineOnlyPreservingWhitespace)) {
                    Text(attr)
                } else {
                    Text(displayText)
                }
            }
            .font(.system(size: 13))
            .lineSpacing(3.5)
            .foregroundStyle(isUser ? CinemaTheme.primary.opacity(0.84) : CinemaTheme.primary)
            .textSelection(.enabled)

            if !actions.isEmpty {
                CinemaFlowLayout(spacing: 6, lineSpacing: 6) {
                    ForEach(actions) { act in
                        Button {
                            store.handleDeepLink(act.url)
                        } label: {
                            HStack(spacing: 5) {
                                Image(systemName: act.isPlay ? "play.fill" : "film")
                                    .font(.system(size: 10.5))
                                Text(act.label)
                                    .font(.system(size: 12, weight: .semibold))
                                    .lineLimit(1)
                            }
                            .foregroundStyle(act.isPlay ? .white : Color.black.opacity(0.92))
                            .padding(.horizontal, 11)
                            .frame(height: 28)
                            .background(act.isPlay ? CinemaTheme.amber : CinemaTheme.primary, in: Capsule())
                        }
                        .buttonStyle(CinemaTactileButtonStyle())
                    }
                }
                .padding(.top, 3)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(.leading, isUser ? 0 : 10)
        .overlay(alignment: .leading) {
            if !isUser {
                Capsule()
                    .fill(Color.white.opacity(0.20))
                    .frame(width: 2)
            }
        }
        .padding(.bottom, 2)
    }
}

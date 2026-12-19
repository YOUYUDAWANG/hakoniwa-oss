import SwiftUI

struct CinemaIOSNijikaSheet: View {
    @Environment(CinemaStore.self) private var store
    @Environment(\.dismiss) private var dismiss
    @State private var visibleLimit = 20

    private var chat: CinemaNijikaChat { store.nijikaChat }
    private var ctx: CinemaNijikaContext { store.effectiveNijikaContext }

    private var quickPrompts: [String] {
        if !ctx.title.isEmpty && ctx.title != "影厅" {
            return ["聊聊《\(ctx.title)》值得看吗", "梳理下人物与看点", "推荐类似氛围的作品"]
        }
        return ["今晚看哪部合适？", "帮我找一部想看的片子", "最近片库新入了什么好片？"]
    }

    var body: some View {
        NavigationStack {
            VStack(spacing: 0) {
                ScrollViewReader { proxy in
                    ScrollView {
                        LazyVStack(alignment: .leading, spacing: 16) {
                            if !ctx.summary.isEmpty {
                                VStack(alignment: .leading, spacing: 4) {
                                    Text("当前上下文 · \(ctx.title)")
                                        .font(.system(size: 11, weight: .semibold))
                                        .foregroundStyle(CinemaIOSTheme.tertiary)
                                    Text(ctx.summary)
                                        .font(.system(size: 12.5))
                                        .lineSpacing(3)
                                        .foregroundStyle(CinemaIOSTheme.secondary)
                                        .lineLimit(3)
                                }
                                .padding(.leading, 10)
                                .overlay(alignment: .leading) {
                                    Capsule()
                                        .fill(CinemaIOSTheme.primary.opacity(0.28))
                                        .frame(width: 2)
                                }
                            }

                            if chat.loading && chat.messages.isEmpty && chat.streamingText.isEmpty {
                                HStack(spacing: 8) {
                                    ProgressView().controlSize(.small)
                                    Text("正在载入对话…")
                                        .font(.system(size: 13))
                                        .foregroundStyle(CinemaIOSTheme.secondary)
                                }
                                .padding(.vertical, 12)
                            } else if chat.messages.isEmpty && chat.streamingText.isEmpty {
                                Text("和虹夏聊聊正在看的片子、问台词，或者让她帮你找片入库。")
                                    .font(.system(size: 13))
                                    .lineSpacing(3.5)
                                    .foregroundStyle(CinemaIOSTheme.secondary)
                                    .padding(.vertical, 6)
                            }

                            // 取消 .suffix(16) 硬截断，支持按需加载更早消息与拉取历史
                            if chat.messages.count > visibleLimit {
                                HStack {
                                    Spacer()
                                    Button("加载更早的消息（共 \(chat.messages.count) 条）") {
                                        visibleLimit += 20
                                    }
                                    .font(.system(size: 12, weight: .medium))
                                    .foregroundStyle(CinemaIOSTheme.secondary)
                                    .padding(.horizontal, 12)
                                    .padding(.vertical, 6)
                                    .background(Color.white.opacity(0.07), in: Capsule())
                                    Spacer()
                                }
                            } else if chat.canLoadMoreHistory {
                                HStack {
                                    Spacer()
                                    Button(chat.loading ? "读取中…" : "拉取更早记录") {
                                        visibleLimit += 30
                                        Task { await chat.loadMoreHistory() }
                                    }
                                    .font(.system(size: 12, weight: .medium))
                                    .foregroundStyle(CinemaIOSTheme.secondary)
                                    .padding(.horizontal, 12)
                                    .padding(.vertical, 6)
                                    .background(Color.white.opacity(0.07), in: Capsule())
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
                                    Text(err).font(.system(size: 12.5)).foregroundStyle(CinemaIOSTheme.danger)
                                    Button("刷新对话") { Task { await chat.refresh() } }
                                        .font(.system(size: 12.5, weight: .semibold))
                                        .foregroundStyle(CinemaIOSTheme.primary)
                                }
                            }
                        }
                        .padding(16)
                    }
                    .onChange(of: chat.streamingText) { _, _ in
                        proxy.scrollTo("streaming", anchor: .bottom)
                    }
                    .onChange(of: chat.messages.count) { _, _ in
                        if let last = chat.messages.last?.id {
                            proxy.scrollTo(last, anchor: .bottom)
                        }
                    }
                }

                Divider().overlay(CinemaIOSTheme.hairline)

                if !chat.sending {
                    ScrollView(.horizontal, showsIndicators: false) {
                        HStack(spacing: 6) {
                            ForEach(quickPrompts, id: \.self) { prompt in
                                Button(prompt) {
                                    chat.inputText = prompt
                                    store.nijikaContext.prefill = ""
                                    chat.send(context: ctx)
                                }
                                .font(.system(size: 12, weight: .medium))
                                .foregroundStyle(CinemaIOSTheme.secondary)
                                .padding(.horizontal, 11)
                                .padding(.vertical, 6)
                                .background(Color.white.opacity(0.07), in: Capsule())
                            }
                        }
                        .padding(.horizontal, 12)
                        .padding(.top, 9)
                    }
                }

                HStack(alignment: .bottom, spacing: 8) {
                    TextField("和虹夏说点什么…", text: Bindable(chat).inputText, axis: .vertical)
                        .lineLimit(1...4)
                        .font(.system(size: 14))
                        .padding(.horizontal, 12)
                        .padding(.vertical, 9)
                        .background(Color.white.opacity(0.08), in: RoundedRectangle(cornerRadius: 14, style: .continuous))
                        .overlay(
                            RoundedRectangle(cornerRadius: 14, style: .continuous)
                                .strokeBorder(CinemaIOSTheme.hairline, lineWidth: 0.6)
                        )

                    if chat.sending {
                        Button {
                            chat.stopStreaming()
                        } label: {
                            Image(systemName: "stop.fill")
                                .font(.system(size: 12, weight: .semibold))
                                .foregroundStyle(.white)
                                .frame(width: 34, height: 34)
                                .background(CinemaIOSTheme.danger.opacity(0.88), in: Circle())
                        }
                        .accessibilityLabel("停止生成")
                    } else {
                        let isEmpty = chat.inputText.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
                        Button {
                            store.nijikaContext.prefill = ""
                            chat.send(context: ctx)
                        } label: {
                            Image(systemName: "arrow.up")
                                .font(.system(size: 14, weight: .semibold))
                                .foregroundStyle(isEmpty ? CinemaIOSTheme.tertiary : Color.black.opacity(0.92))
                                .frame(width: 34, height: 34)
                                .background(
                                    isEmpty ? Color.white.opacity(0.10) : CinemaIOSTheme.primary,
                                    in: Circle()
                                )
                        }
                        .disabled(isEmpty)
                    }
                }
                .padding(12)
            }
            .background(CinemaIOSTheme.canvas)
            .navigationTitle("问虹夏")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .topBarTrailing) {
                    Button("收起") { dismiss() }
                }
            }
        }
        .preferredColorScheme(.dark)
        .task(id: store.authEpoch) {
            guard let client = store.client else { return }
            let epoch = store.authEpoch
            chat.bind(client: client) {
                store.authEpoch == epoch && store.client === client
            }
            await chat.refresh()
        }
        .onAppear {
            if !ctx.prefill.isEmpty {
                if chat.inputText.isEmpty { chat.inputText = ctx.prefill }
                store.nijikaContext.prefill = ""
            }
        }
    }

    private func messageEntry(role: String, text: String, pending: Bool) -> some View {
        let isUser = role == "user"
        let actions = CinemaDeepLinkAction.extract(from: text)
        let displayText = CinemaDeepLinkAction.stripMarkdown(from: text) + (pending ? " …" : "")
        return VStack(alignment: .leading, spacing: 5) {
            Text(isUser ? "我" : "虹夏")
                .font(.system(size: 11, weight: .semibold))
                .foregroundStyle(isUser ? CinemaIOSTheme.tertiary : CinemaIOSTheme.secondary)
            Group {
                if let attr = try? AttributedString(markdown: displayText, options: .init(interpretedSyntax: .inlineOnlyPreservingWhitespace)) {
                    Text(attr)
                } else {
                    Text(displayText)
                }
            }
            .font(.system(size: 14))
            .lineSpacing(3.5)
            .foregroundStyle(isUser ? CinemaIOSTheme.primary.opacity(0.84) : CinemaIOSTheme.primary)

            if !actions.isEmpty {
                CinemaIOSFlowLayout(spacing: 6, lineSpacing: 6) {
                    ForEach(actions) { act in
                        Button {
                            dismiss()
                            store.handleDeepLink(act.url)
                        } label: {
                            Label(act.label, systemImage: act.isPlay ? "play.fill" : "film")
                                .font(.system(size: 12.5, weight: .semibold))
                                .foregroundStyle(act.isPlay ? .white : Color.black.opacity(0.92))
                                .padding(.horizontal, 12)
                                .frame(height: 30)
                                .background(act.isPlay ? CinemaIOSTheme.amber : CinemaIOSTheme.primary, in: Capsule())
                        }
                    }
                }
                .padding(.top, 2)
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
    }
}

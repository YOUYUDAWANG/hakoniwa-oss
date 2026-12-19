import SwiftUI

/// 书箱页内共读问小夏：直接连接箱庭 `/api/chat/threads` 与主线对话，附带当前书籍、章节与选段防剧透上下文。
struct ShuxiCoReadingView: View {
    @Environment(ShuxiModel.self) private var life
    @Environment(\.openURL) private var openURL

    let bookId: Int
    let bookTitle: String
    let chapter: String
    let quote: String
    let initialPrefill: String
    var spoilerMode: String = "protect"

    @State private var chat = CoReadingChat()

    private var prompts: [String] {
        quote.isEmpty
            ? ["梳理一下当前人物关系", "这一章的氛围或伏笔怎么理解？"]
            : ["解释一下这段语境", "这句话里人物的心情是怎样的？", "记住我的阅读想法"]
    }

    var body: some View {
        Group {
            if chat.isCurrent {
                conversation
            } else {
                Text("登录已变化，请回到书页重新打开共读。")
                    .font(.footnote)
            }
        }
        .task {
            guard let client = life.client else { return }
            let model = life
            let epoch = model.authEpoch
            let wasOwner = model.owner
            chat.bind(client: client, prefill: initialPrefill) {
                model.authEpoch == epoch && model.client === client && (!wasOwner || model.owner)
            }
            await chat.refresh()
        }
    }

    private var conversation: some View {
        VStack(spacing: 0) {
            ScrollViewReader { proxy in
                ScrollView {
                    LazyVStack(alignment: .leading, spacing: 14) {
                        if chat.loading && chat.messages.isEmpty && chat.streamingText.isEmpty {
                            HStack(spacing: 8) {
                                ProgressView().controlSize(.small)
                                Text("正在连接小夏主对话…")
                                    .font(.footnote)
                                    .foregroundStyle(ShuxiTheme.secondary)
                            }
                            .frame(maxWidth: .infinity, alignment: .center)
                            .padding(.vertical, 32)
                        } else if chat.messages.isEmpty && !chat.loading && chat.streamingText.isEmpty {
                            Text("把这一句发给虹夏，她会在你的已读范围内陪你聊。")
                                .font(.footnote)
                                .foregroundStyle(ShuxiTheme.secondary)
                        }
                        ForEach(chat.messages.suffix(12)) { msg in
                            messageRow(msg)
                        }
                        if chat.sending && chat.streamingText.isEmpty {
                            bubble(role: "assistant", text: "正在思考", pending: true)
                                .id("bottom-anchor")
                        } else if !chat.streamingText.isEmpty {
                            bubble(role: "assistant", text: chat.streamingText, pending: true)
                                .id("bottom-anchor")
                        } else {
                            Color.clear.frame(height: 1).id("bottom-anchor")
                        }
                    }
                    .padding(16)
                }
                .scrollDismissesKeyboard(.interactively)
                .onChange(of: chat.messages.last?.id) { _, _ in
                    withAnimation(.easeOut(duration: 0.16)) {
                        proxy.scrollTo("bottom-anchor", anchor: .bottom)
                    }
                }
                .onChange(of: chat.streamingText) { _, _ in
                    withAnimation(.easeOut(duration: 0.16)) {
                        proxy.scrollTo("bottom-anchor", anchor: .bottom)
                    }
                }
                .onChange(of: chat.sending) { _, sending in
                    if sending {
                        withAnimation(.easeOut(duration: 0.16)) {
                            proxy.scrollTo("bottom-anchor", anchor: .bottom)
                        }
                    }
                }
            }

            if let previous = chat.previousDraft {
                HStack(spacing: 8) {
                    Text("未确认送达：\(previous)")
                        .font(.caption)
                        .foregroundStyle(ShuxiTheme.secondary)
                        .lineLimit(1)
                    Spacer()
                    Button("回填") {
                        chat.inputText = previous
                    }
                    .font(.caption.weight(.semibold))
                    .foregroundStyle(ShuxiTheme.accent)
                    .buttonStyle(.plain)
                }
                .padding(.horizontal, 14)
                .padding(.vertical, 6)
                .background(ShuxiTheme.surfaceSubtle)
            }

            if let streamError = chat.streamError {
                HStack(spacing: 8) {
                    Text(streamError)
                        .font(.caption)
                        .foregroundStyle(BookHighlightPalette.color("rose"))
                        .lineLimit(2)
                    Spacer()
                    Button("刷新") { Task { await chat.refresh() } }
                        .font(.caption.weight(.semibold))
                        .foregroundStyle(ShuxiTheme.accent)
                        .buttonStyle(.plain)
                        .disabled(chat.loading || chat.sending)
                }
                .padding(.horizontal, 14)
                .padding(.vertical, 6)
                .background(BookHighlightPalette.color("rose").opacity(0.10))
            }

            // 快捷伴读提问条常驻输入框上方，不再仅空会话才可见
            FlowLayoutPills(items: prompts) { suggestion in
                HibiHaptics.selection()
                let prefix = quote.isEmpty ? "" : "我在《\(bookTitle)》看到这段：\n「\(String(quote.prefix(240)))」\n"
                chat.inputText = prefix + suggestion
            }
            .padding(.horizontal, 14)
            .padding(.top, 8)
            .padding(.bottom, 4)

            Divider().overlay(ShuxiTheme.hairline)

            composerBar
        }
        .background(ShuxiTheme.canvas)
        .toolbar {
            if let url = chat.handoffURL, UIApplication.shared.canOpenURL(url) {
                ToolbarItem(placement: .topBarTrailing) {
                    Button {
                        openURL(url)
                    } label: {
                        Image(systemName: "arrow.up.right.square")
                    }
                    .foregroundStyle(ShuxiTheme.secondary)
                    .accessibilityLabel("在箱庭中打开")
                }
            }
        }
    }

    private var emptyPromptView: some View {
        VStack(alignment: .leading, spacing: 10) {
            Text("把这一句发给虹夏，她会在你的已读范围内陪你聊。")
                .font(.footnote)
                .foregroundStyle(ShuxiTheme.secondary)
            FlowLayoutPills(items: prompts) { suggestion in
                let prefix = quote.isEmpty ? "" : "我在《\(bookTitle)》看到这段：\n「\(String(quote.prefix(240)))」\n"
                chat.inputText = prefix + suggestion
            }
        }
    }

    @ViewBuilder
    private func messageRow(_ msg: ChatMessage) -> some View {
        let text = msg.plainText
        if !text.isEmpty {
            bubble(role: msg.role, text: text, pending: false)
                .id(msg.id)
        }
    }

    private func bubble(role: String, text: String, pending: Bool) -> some View {
        let isUser = role == "user"
        return HStack {
            if isUser { Spacer(minLength: 42) }
            VStack(alignment: .leading, spacing: 4) {
                Text(isUser ? "我" : "虹夏")
                    .font(.caption2.weight(.semibold))
                    .foregroundStyle(isUser ? ShuxiTheme.accent : ShuxiTheme.secondary)
                let display = text + (pending ? " …" : "")
                if let md = try? AttributedString(markdown: display, options: .init(interpretedSyntax: .inlineOnlyPreservingWhitespace)) {
                    Text(md)
                        .font(.subheadline)
                        .foregroundStyle(ShuxiTheme.primary)
                        .textSelection(.enabled)
                } else {
                    Text(display)
                        .font(.subheadline)
                        .foregroundStyle(ShuxiTheme.primary)
                        .textSelection(.enabled)
                }
            }
            .padding(.horizontal, 12)
            .padding(.vertical, 9)
            .background(
                isUser ? ShuxiTheme.surfaceSubtle : ShuxiTheme.surfaceElevated,
                in: RoundedRectangle(cornerRadius: 14, style: .continuous)
            )
            if !isUser { Spacer(minLength: 32) }
        }
    }

    private var composerBar: some View {
        @Bindable var chat = chat
        return HStack(alignment: .bottom, spacing: 10) {
            TextField("和小夏聊聊这一段…", text: $chat.inputText, axis: .vertical)
                .lineLimit(1...4)
                .font(.subheadline)
                .padding(.horizontal, 12)
                .padding(.vertical, 8)
                .background(ShuxiTheme.surfaceSubtle, in: RoundedRectangle(cornerRadius: 16, style: .continuous))
            Button {
                HibiHaptics.light()
                chat.send(bookID: bookId, title: bookTitle, chapter: chapter, quote: quote, spoilerMode: spoilerMode)
            } label: {
                Image(systemName: chat.sending ? "ellipsis" : "arrow.up")
                    .font(.system(size: 14, weight: .semibold))
                    .foregroundStyle(ShuxiTheme.primaryButtonFg)
                    .frame(width: 36, height: 36)
                    .background(
                        chat.inputText.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty || chat.sending
                            ? ShuxiTheme.tertiary : ShuxiTheme.primaryButtonBg,
                        in: Circle()
                    )
                    .frame(width: 44, height: 44)
                    .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .accessibilityLabel("发送共读问题")
            .disabled(chat.inputText.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty || chat.sending)
        }
        .padding(.horizontal, 14)
        .padding(.vertical, 10)
    }
}

private struct FlowLayoutPills: View {
    let items: [String]
    let onTap: (String) -> Void

    var body: some View {
        ScrollView(.horizontal, showsIndicators: false) {
            HStack(spacing: 8) {
                ForEach(items, id: \.self) { item in
                    Button(item) { onTap(item) }
                        .font(.caption)
                        .foregroundStyle(ShuxiTheme.primary)
                        .padding(.horizontal, 12)
                        .padding(.vertical, 7)
                        .background(ShuxiTheme.surfaceSubtle, in: Capsule())
                        .buttonStyle(.plain)
                }
            }
        }
    }
}

/// 共读只在当前页面、当前登录内接续。获取主聊可共享，发送本身不重试。
@MainActor @Observable
final class CoReadingChat {
    private(set) var threadID: Int?
    private(set) var messages: [ChatMessage] = []
    private(set) var loading = false
    private(set) var sending = false
    private(set) var streamingText = ""
    private(set) var streamError: String?
    private(set) var previousDraft: String?
    var inputText = ""
    private var client: LifeClient?
    private var valid: () -> Bool = { true }
    @ObservationIgnored private var lookup: Task<Int?, Never>?

    var isCurrent: Bool { valid() }
    var handoffURL: URL? {
        guard isCurrent, let threadID else { return nil }
        return URL(string: "hakoniwa://chat?thread=\(threadID)")
    }

    func bind(client: LifeClient, prefill: String, isCurrent: @escaping () -> Bool) {
        guard self.client == nil else { return }
        self.client = client
        let session = client.sessionID
        valid = { client.sessionID == session && isCurrent() }
        if inputText.isEmpty { inputText = prefill }
    }

    private func resolve() async -> Int? {
        guard let client, isCurrent else { return nil }
        if let threadID { return threadID }
        if lookup == nil {
            lookup = Task {
                guard isCurrent,
                      let list = try? await client.chatRead("api/chat/threads?limit=30&pins=1", as: ChatThreadsResponse.self)
                else { return nil }
                let main = list.pinned.filter { $0.pin == "main" }
                guard main.count == 1, let item = main.first, !item.archived, item.id > 0 else { return nil }
                return item.id
            }
        }
        let id = await lookup?.value
        lookup = nil
        guard isCurrent else { return nil }
        threadID = id
        if id == nil { streamError = "未确认箱庭主对话，暂时不能发送。" }
        return id
    }

    func refresh() async {
        guard !loading, !sending, let client, isCurrent else { return }
        loading = true
        defer { loading = false }
        streamError = nil
        guard let id = await resolve(), isCurrent else { return }
        let before = Dictionary(messages.map { ($0.id, $0) }, uniquingKeysWith: { _, last in last })
        do {
            let detail = try await client.chatRead("api/chat/threads/\(id)?limit=20", as: ChatThreadDetailResponse.self)
            guard isCurrent, threadID == id else { return }
            guard detail.thread.id == id, !detail.thread.archived else {
                threadID = nil
                streamError = "主对话已变化，请重新核对。"
                return
            }
            // 预读期间可能刚收到新消息，或同一占位消息已经变成了完成态。
            let newer = messages.filter { before[$0.id] != $0 }
            let ids = Set(newer.map(\.id))
            messages = detail.messages.filter { !ids.contains($0.id) } + newer
        } catch {
            guard isCurrent else { return }
            switch error {
            case LifeFailure.http(401, _), LifeFailure.http(403, _), LifeFailure.http(404, _):
                threadID = nil
                messages = []
            default: break
            }
            if !sending && streamError == nil { streamError = "暂时无法读取主对话。" }
        }
    }

    @discardableResult
    func send(bookID: Int, title: String, chapter: String, quote: String, spoilerMode: String = "protect") -> Task<Void, Never>? {
        let original = inputText
        let text = original.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !text.isEmpty, !sending, let client, isCurrent else { return nil }
        // 在按钮回调内领取这一稿，不能等到 Task 启动才读取新输入。
        sending = true
        inputText = ""
        streamingText = ""
        streamError = nil
        let body: [String: Any] = [
            "text": text,
            "scope": ["area": "books", "object": String(bookID), "label": "《\(title)》"],
            "focus": ["kind": "book", "id": String(bookID), "title": "《\(title)》",
                      "subtitle": chapter, "summary": String(quote.prefix(400)),
                      "spoiler_mode": spoilerMode],
        ]
        return Task {
            var accepted = false
            defer {
                sending = false
                if isCurrent && !accepted {
                    if inputText.isEmpty { inputText = original }
                    else { previousDraft = original }
                }
            }
            guard let id = await resolve(), isCurrent, threadID == id else { return }
            do {
                for try await frame in client.streamChat("api/chat/threads/\(id)/messages", json: body) {
                    guard isCurrent, threadID == id else { return }
                    switch frame {
                    case let .start(_, payload):
                        guard payload.thread.id == id else {
                            streamError = "对话不匹配，请在箱庭核对。"
                            return
                        }
                        accepted = true
                        if let user = payload.user { upsert(user) }
                    case let .nijika(_, snap):
                        if snap.messageId > 0 { accepted = true }
                        if !snap.text.isEmpty { streamingText = snap.text }
                    case let .done(_, message):
                        accepted = true
                        streamingText = ""
                        upsert(message)
                        return
                    case let .error(_, message, detail):
                        if let message, message.id > 0 { accepted = true; upsert(message) }
                        streamingText = ""
                        streamError = detail ?? "回复出错，请刷新主对话核对。"
                        return
                    case .ignored:
                        break
                    }
                }
            } catch {
                // 抛错与没有终帧的正常 EOF 都可能发生在服务端受理前或受理后。
            }
            guard isCurrent else { return }
            streamingText = ""
            streamError = accepted ? "问题已送达，回复中断。请刷新主对话查看。"
                                   : "未确认送达，请先刷新主对话核对。"
        }
    }

    private func upsert(_ message: ChatMessage) {
        if let i = messages.firstIndex(where: { $0.id == message.id }) { messages[i] = message }
        else { messages.append(message) }
    }
}

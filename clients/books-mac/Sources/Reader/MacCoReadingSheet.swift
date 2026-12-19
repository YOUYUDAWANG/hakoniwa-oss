import AppKit
import SwiftUI

struct MacReadingQuestion: Identifiable, Hashable {
    let id = UUID()
    let bookId: Int
    let bookTitle: String
    let chapter: String
    let quote: String
    let initialPrefill: String
    var spoilerMode: String = "protect"
}

/// 书箱 Mac 页内共读问小夏：复用箱庭主对话 `/api/chat/threads` 与 SSE 流，附带书籍、章节与选段上下文（防剧透）。
@MainActor
@Observable
final class MacCoReadingChat {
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
        sending = true
        inputText = ""
        streamingText = ""
        streamError = nil
        let body: [String: Any] = [
            "text": text,
            "scope": ["area": "books", "object": String(bookID), "label": "《\(title)》"],
            "focus": [
                "kind": "book",
                "id": String(bookID),
                "title": "《\(title)》",
                "subtitle": chapter,
                "summary": String(quote.prefix(400)),
                "spoiler_mode": spoilerMode,
            ],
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
                // 保持与 iOS 一致：未知中断不静默重发，由用户刷新核对。
            }
            guard isCurrent else { return }
            streamingText = ""
            streamError = accepted
                ? "问题已送达，回复中断。请刷新主对话查看。"
                : "未确认送达，请先刷新主对话核对。"
        }
    }

    private func upsert(_ message: ChatMessage) {
        if let i = messages.firstIndex(where: { $0.id == message.id }) { messages[i] = message }
        else { messages.append(message) }
    }
}

struct MacCoReadingSheet: View {
    @Environment(ShuxiModel.self) private var life
    @Environment(\.dismiss) private var dismiss

    let question: MacReadingQuestion
    @State private var chat = MacCoReadingChat()

    private var prompts: [String] {
        question.quote.isEmpty
            ? ["梳理一下当前人物关系", "这一章的氛围或伏笔怎么理解？"]
            : ["解释一下这段语境", "这句话里人物的心情是怎样的？", "记住我的阅读想法"]
    }

    var body: some View {
        VStack(spacing: 0) {
            header
            Divider().opacity(0.35)

            if life.client == nil {
                VStack(spacing: 12) {
                    Image(systemName: "wifi.slash")
                        .font(.system(size: 30, weight: .light))
                        .foregroundStyle(MacShuxiTheme.labelSecondary)
                    Text("连接箱庭书库后才能和小夏共读")
                        .font(.system(size: 14))
                        .foregroundStyle(MacShuxiTheme.labelSecondary)
                }
                .frame(maxWidth: .infinity, maxHeight: .infinity)
            } else if !chat.isCurrent {
                Text("登录状态已变化，请关闭后重新打开共读。")
                    .font(.system(size: 13))
                    .foregroundStyle(MacShuxiTheme.labelSecondary)
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
            } else {
                conversation
            }
        }
        .background(MacShuxiTheme.canvas)
        .frame(width: 560, height: 600)
        .task {
            guard let client = life.client else { return }
            let model = life
            let epoch = model.authEpoch
            let wasOwner = model.owner
            chat.bind(client: client, prefill: question.initialPrefill) {
                model.authEpoch == epoch && model.client === client && (!wasOwner || model.owner)
            }
            await chat.refresh()
        }
    }

    private var header: some View {
        HStack(spacing: 12) {
            VStack(alignment: .leading, spacing: 3) {
                Text("问小夏 · 共读")
                    .font(.system(size: 16, weight: .semibold))
                    .foregroundStyle(MacShuxiTheme.label)
                Text([question.bookTitle, question.chapter].filter { !$0.isEmpty }.joined(separator: " · "))
                    .font(.system(size: 12))
                    .foregroundStyle(MacShuxiTheme.labelSecondary)
                    .lineLimit(1)
            }
            Spacer()
            if let url = chat.handoffURL {
                Button {
                    NSWorkspace.shared.open(url)
                } label: {
                    Label("在箱庭打开", systemImage: "arrow.up.right.square")
                        .font(.system(size: 12))
                }
                .buttonStyle(.bordered)
                .controlSize(.small)
            }
            Button("完成") { dismiss() }
                .keyboardShortcut(.cancelAction)
        }
        .padding(.horizontal, 18)
        .padding(.vertical, 14)
    }

    private var conversation: some View {
        VStack(spacing: 0) {
            ScrollViewReader { proxy in
                ScrollView {
                    LazyVStack(alignment: .leading, spacing: 14) {
                        if !question.quote.isEmpty {
                            VStack(alignment: .leading, spacing: 4) {
                                Text("当前引用的段落（仅在已读范围内讨论）")
                                    .font(.system(size: 11, weight: .medium))
                                    .foregroundStyle(MacShuxiTheme.labelSecondary)
                                Text("「\(question.quote)」")
                                    .font(.system(size: 13, design: .serif))
                                    .foregroundStyle(MacShuxiTheme.label)
                                    .lineLimit(5)
                            }
                            .padding(12)
                            .frame(maxWidth: .infinity, alignment: .leading)
                            .background(MacShuxiTheme.elevated, in: RoundedRectangle(cornerRadius: 12, style: .continuous))
                        }

                        if chat.loading && chat.messages.isEmpty && chat.streamingText.isEmpty {
                            HStack(spacing: 8) {
                                ProgressView().controlSize(.small)
                                Text("正在连接小夏主对话…")
                                    .font(.system(size: 12.5))
                                    .foregroundStyle(MacShuxiTheme.labelSecondary)
                            }
                            .frame(maxWidth: .infinity)
                            .padding(.vertical, 28)
                        } else if chat.messages.isEmpty && !chat.loading && chat.streamingText.isEmpty {
                            Text("把这一句发给虹夏，她会在你的已读范围内陪你聊。")
                                .font(.system(size: 12.5))
                                .foregroundStyle(MacShuxiTheme.labelSecondary)
                        }

                        ForEach(chat.messages.suffix(12)) { msg in
                            let text = msg.plainText
                            if !text.isEmpty {
                                bubble(role: msg.role, text: text, pending: false)
                                    .id(msg.id)
                            }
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
                    .padding(18)
                }
                .onChange(of: chat.messages.last?.id) { _, _ in
                    proxy.scrollTo("bottom-anchor", anchor: .bottom)
                }
                .onChange(of: chat.streamingText) { _, _ in
                    proxy.scrollTo("bottom-anchor", anchor: .bottom)
                }
                .onChange(of: chat.sending) { _, sending in
                    if sending { proxy.scrollTo("bottom-anchor", anchor: .bottom) }
                }
            }

            if let previous = chat.previousDraft {
                HStack(spacing: 8) {
                    Text("未确认送达：\(previous)")
                        .font(.system(size: 11.5))
                        .foregroundStyle(MacShuxiTheme.labelSecondary)
                        .lineLimit(1)
                    Spacer()
                    Button("回填") { chat.inputText = previous }
                        .font(.system(size: 11.5, weight: .semibold))
                        .foregroundStyle(MacShuxiTheme.accentAdaptive)
                        .buttonStyle(.plain)
                }
                .padding(.horizontal, 16)
                .padding(.vertical, 6)
                .background(MacShuxiTheme.surfaceSubtle)
            }

            if let err = chat.streamError {
                HStack(spacing: 10) {
                    Text(err)
                        .font(.system(size: 12))
                        .foregroundStyle(MacShuxiTheme.rose)
                    Spacer()
                    Button("刷新主对话") {
                        Task { await chat.refresh() }
                    }
                    .controlSize(.small)
                    .disabled(chat.loading || chat.sending)
                }
                .padding(.horizontal, 16)
                .padding(.vertical, 6)
                .background(MacShuxiTheme.rose.opacity(0.08))
            }

            ScrollView(.horizontal, showsIndicators: false) {
                HStack(spacing: 8) {
                    ForEach(prompts, id: \.self) { prompt in
                        Button(prompt) {
                            let prefix = question.quote.isEmpty
                                ? ""
                                : "我在《\(question.bookTitle)》看到这段：\n「\(String(question.quote.prefix(240)))」\n"
                            chat.inputText = prefix + prompt
                        }
                        .font(.system(size: 11.5))
                        .foregroundStyle(MacShuxiTheme.label)
                        .padding(.horizontal, 10)
                        .padding(.vertical, 5)
                        .background(MacShuxiTheme.surfaceSubtle, in: Capsule())
                        .buttonStyle(.plain)
                    }
                }
                .padding(.horizontal, 14)
                .padding(.vertical, 7)
            }

            Divider().opacity(0.35)

            @Bindable var chat = chat
            HStack(alignment: .bottom, spacing: 10) {
                TextField("和小夏聊聊这一段…", text: $chat.inputText, axis: .vertical)
                    .textFieldStyle(.plain)
                    .lineLimit(1...5)
                    .font(.system(size: 13.5))
                    .padding(.horizontal, 12)
                    .padding(.vertical, 9)
                    .background(MacShuxiTheme.elevated, in: RoundedRectangle(cornerRadius: 12, style: .continuous))
                    .onSubmit {
                        sendCurrent()
                    }
                Button {
                    sendCurrent()
                } label: {
                    Text(chat.sending ? "发送中…" : "发送")
                        .font(.system(size: 12.5, weight: .semibold))
                        .foregroundStyle(MacShuxiTheme.primaryButtonFg)
                        .padding(.horizontal, 16)
                        .frame(height: 32)
                        .background(
                            chat.inputText.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty || chat.sending
                                ? MacShuxiTheme.labelTertiary : MacShuxiTheme.primaryButtonBg,
                            in: Capsule()
                        )
                }
                .buttonStyle(MacShuxiPressStyle())
                .keyboardShortcut(.return, modifiers: [.command])
                .disabled(chat.inputText.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty || chat.sending)
            }
            .padding(14)
        }
    }

    private func sendCurrent() {
        chat.send(
            bookID: question.bookId,
            title: question.bookTitle,
            chapter: question.chapter,
            quote: question.quote,
            spoilerMode: question.spoilerMode
        )
    }

    private func bubble(role: String, text: String, pending: Bool) -> some View {
        let isUser = role == "user"
        let display = text + (pending ? " …" : "")
        return HStack {
            if isUser { Spacer(minLength: 48) }
            VStack(alignment: .leading, spacing: 4) {
                Text(isUser ? "我" : "虹夏")
                    .font(.system(size: 11, weight: .semibold))
                    .foregroundStyle(isUser ? MacShuxiTheme.accentAdaptive : MacShuxiTheme.labelSecondary)
                if let md = try? AttributedString(markdown: display, options: .init(interpretedSyntax: .inlineOnlyPreservingWhitespace)) {
                    Text(md)
                        .font(.system(size: 13.5))
                        .foregroundStyle(MacShuxiTheme.label)
                        .textSelection(.enabled)
                } else {
                    Text(display)
                        .font(.system(size: 13.5))
                        .foregroundStyle(MacShuxiTheme.label)
                        .textSelection(.enabled)
                }
            }
            .padding(.horizontal, 12)
            .padding(.vertical, 9)
            .background(
                isUser ? MacShuxiTheme.accentAdaptive.opacity(0.14) : MacShuxiTheme.elevated,
                in: RoundedRectangle(cornerRadius: 12, style: .continuous)
            )
            if !isUser { Spacer(minLength: 36) }
        }
    }
}

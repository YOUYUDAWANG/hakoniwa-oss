import SwiftUI

struct WristHistory: View {
    @ObservedObject var rec: WatchRecorder
    @State private var message: String?
    @State private var working = false
    @State private var clips: [String: String] = [:]
    @State private var expanded: String?
    @State private var deleting: WristEntry?

    var body: some View {
        if rec.recent.isEmpty && rec.savedAudio.isEmpty {
            Text("暂无记录").foregroundStyle(.secondary)
        }
        if working { ProgressView() }
        if let message { Text(message).font(.caption) }
        ForEach(rec.savedAudio, id: \.self) { url in
            Button("重新转写为速记") {
                Task {
                    working = true
                    defer { working = false }
                    do { try await rec.transcribeSaved(url); message = nil }
                    catch { message = "未能转写，原音仍保留" }
                }
            }.disabled(working)
            Button("删除原音", role: .destructive) {
                do { try rec.removeSaved(url) } catch { message = "删除失败" }
            }.disabled(working)
        }
        ForEach(rec.recent) { item in
            let text = clips[item.id] ?? item.text
            Button {
                expanded = expanded == item.id ? nil : item.id
            } label: {
                VStack(alignment: .leading, spacing: 4) {
                    HStack {
                        Text(label(item.kind))
                        Spacer()
                        Text(item.date, style: .relative)
                    }.font(.caption2).foregroundStyle(WatchFacePalette.sand)
                    Text(text).lineLimit(expanded == item.id ? nil : 3)
                        .fixedSize(horizontal: false, vertical: true)
                }.multilineTextAlignment(.leading)
            }.buttonStyle(.plain)
            if expanded == item.id {
                if item.kind == .bookmark && clips[item.id] == nil {
                    Button("刷新片段") { Task { await refresh(item) } }
                        .disabled(working).task(id: item.id) { await refresh(item) }
                }
                if item.kind != .bookmark || clips[item.id]?.isEmpty == false {
                    Button("朗读") { WatchVoiceSpeaker.shared.toggleSpeak(text) }
                    if item.archived == true {
                        Text("已存入箱庭笔记").font(.caption)
                    } else if item.kind != .reply {
                        Button("存入箱庭笔记") {
                            Task {
                                working = true
                                defer { working = false }
                                do { try await rec.archive(item, text: text); message = nil }
                                catch { message = "保存未确认，请核对笔记" }
                            }
                        }.disabled(working)
                    }
                }
                Button("从手表移除", role: .destructive) { deleting = item }.disabled(working)
            }
            Divider()
        }
        .alert("从手表移除？", isPresented: Binding(get: { deleting != nil }, set: { if !$0 { deleting = nil } }),
               presenting: deleting) { entry in
            Button("移除", role: .destructive) {
                do { try rec.forget(entry) } catch { message = "移除失败" }
            }
            Button("取消", role: .cancel) {}
        } message: { entry in
            Text(entry.archived == true ? "已保存的箱庭笔记不受影响。" : "未另存的内容将无法恢复。")
        }
    }

    private func label(_ kind: WristEntry.Kind) -> String {
        switch kind {
        case .bookmark: "标记"
        case .memo: "速记"
        case .reply: "虹夏"
        case .unsent: "送达未确认"
        }
    }

    private func refresh(_ mark: WristEntry) async {
        guard !working else { return }
        working = true
        defer { working = false }
        message = nil
        do {
            let result = try await WatchDirectClient.shared.bookmarkClips(on: mark.date)
            for item in rec.recent where item.kind == .bookmark {
                if let text = result[item.id], !text.isEmpty { clips[item.id] = text }
            }
            if result[mark.id] == nil { message = "尚未查到这条标记" }
        } catch {
            if !Task.isCancelled { message = "片段暂时不可用" }
        }
    }
}

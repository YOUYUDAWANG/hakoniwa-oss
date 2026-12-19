import AppKit
import SwiftUI
import UniformTypeIdentifiers

/// 书籍元数据与自定义封面编辑（对齐 iOS `BookMetadataEditSheet`：书名 / 作者 / 阅读状态 / 书架标签 / 更换封面）。
struct MacBookMetadataSheet: View {
    @Environment(ShuxiModel.self) private var life
    @Environment(\.dismiss) private var dismiss

    let book: LibraryBook
    @State private var title: String
    @State private var authors: String
    @State private var status: String
    @State private var tagsText: String
    @State private var previewCover: ShuxiImage?
    @State private var pickedCoverData: Data?
    @State private var saving = false

    init(book: LibraryBook) {
        self.book = book
        _title = State(initialValue: book.title)
        _authors = State(initialValue: book.authors)
        _status = State(initialValue: book.readingStatus)
        _tagsText = State(initialValue: book.shelfTags.joined(separator: " "))
    }

    private var existingShelfTags: [String] {
        MacShelfFiltering.collectTags(from: life.books.library)
    }

    private var currentTags: [String] {
        tagsText
            .components(separatedBy: CharacterSet(charactersIn: " ,，、"))
            .map { $0.trimmingCharacters(in: .whitespacesAndNewlines) }
            .filter { !$0.isEmpty }
    }

    private func toggleTag(_ tag: String) {
        var list = currentTags
        if let idx = list.firstIndex(of: tag) {
            list.remove(at: idx)
        } else {
            list.append(tag)
        }
        tagsText = list.joined(separator: " ")
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 18) {
            HStack {
                Text("编辑书目")
                    .font(.system(size: 18, weight: .semibold))
                    .foregroundStyle(MacShuxiTheme.label)
                Spacer()
                Button("取消") { dismiss() }
                    .buttonStyle(.plain)
                    .foregroundStyle(MacShuxiTheme.labelSecondary)
                Button {
                    Task { await save() }
                } label: {
                    Text(saving ? "保存中…" : "保存")
                        .font(.system(size: 12.5, weight: .semibold))
                        .foregroundStyle(MacShuxiTheme.primaryButtonFg)
                        .padding(.horizontal, 16)
                        .frame(height: 28)
                        .background(MacShuxiTheme.primaryButtonBg, in: Capsule())
                }
                .buttonStyle(MacShuxiPressStyle())
                .disabled(saving || title.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
            }

            Rectangle().fill(MacShuxiTheme.hairline).frame(height: 0.5)

            HStack(alignment: .top, spacing: 18) {
                Group {
                    if let previewCover {
                        Image(nsImage: previewCover)
                            .resizable()
                            .scaledToFill()
                    } else {
                        MacBookCover(book: book)
                    }
                }
                .frame(width: 82, height: 123)
                .clipShape(RoundedRectangle(cornerRadius: 8, style: .continuous))
                .shadow(color: .black.opacity(0.12), radius: 6, x: 0, y: 3)

                VStack(alignment: .leading, spacing: 10) {
                    Text("封面")
                        .font(.system(size: 12, weight: .medium))
                        .foregroundStyle(MacShuxiTheme.labelSecondary)
                    Button {
                        pickCoverFromFinder()
                    } label: {
                        Label("从本机选择新封面…", systemImage: "photo")
                            .font(.system(size: 12.5, weight: .medium))
                            .foregroundStyle(MacShuxiTheme.label)
                            .padding(.horizontal, 12)
                            .frame(height: 30)
                            .background(MacShuxiTheme.surfaceSubtle, in: Capsule())
                    }
                    .buttonStyle(MacShuxiPressStyle())
                    Text("更换后会自动同步到所有设备的书架。")
                        .font(.system(size: 11.5))
                        .foregroundStyle(MacShuxiTheme.labelTertiary)
                }
            }

            VStack(alignment: .leading, spacing: 12) {
                fieldRow("书名") {
                    TextField("书名", text: $title)
                        .textFieldStyle(.plain)
                        .padding(.horizontal, 10)
                        .frame(height: 30)
                        .background(MacShuxiTheme.surfaceSubtle, in: RoundedRectangle(cornerRadius: 8, style: .continuous))
                }
                fieldRow("作者") {
                    TextField("作者", text: $authors)
                        .textFieldStyle(.plain)
                        .padding(.horizontal, 10)
                        .frame(height: 30)
                        .background(MacShuxiTheme.surfaceSubtle, in: RoundedRectangle(cornerRadius: 8, style: .continuous))
                }
                fieldRow("阅读状态") {
                    Picker("", selection: $status) {
                        Text("在读").tag("reading")
                        Text("已读").tag("finished")
                        Text("想读").tag("want")
                    }
                    .pickerStyle(.segmented)
                    .labelsHidden()
                    .frame(width: 240)
                    Spacer()
                }
                fieldRow("书架标签") {
                    TextField("空格或逗号分隔，如：文学 日语 哲学", text: $tagsText)
                        .textFieldStyle(.plain)
                        .padding(.horizontal, 10)
                        .frame(height: 30)
                        .background(MacShuxiTheme.surfaceSubtle, in: RoundedRectangle(cornerRadius: 8, style: .continuous))
                }
                if !existingShelfTags.isEmpty {
                    let activeSet = Set(currentTags)
                    HStack(alignment: .top, spacing: 12) {
                        Text("已有标签")
                            .font(.system(size: 11.5))
                            .foregroundStyle(MacShuxiTheme.labelTertiary)
                            .frame(width: 64, alignment: .trailing)
                            .padding(.top, 4)
                        MacFlowWrapLayout(spacing: 6) {
                            ForEach(existingShelfTags, id: \.self) { tag in
                                let active = activeSet.contains(tag)
                                Button {
                                    toggleTag(tag)
                                } label: {
                                    Text(tag)
                                        .font(.system(size: 11.5, weight: active ? .semibold : .regular))
                                        .foregroundStyle(active ? MacShuxiTheme.primaryButtonFg : MacShuxiTheme.labelSecondary)
                                        .padding(.horizontal, 10)
                                        .padding(.vertical, 4)
                                        .background(active ? MacShuxiTheme.primaryButtonBg : MacShuxiTheme.surfaceSubtle, in: Capsule())
                                }
                                .buttonStyle(.plain)
                            }
                        }
                    }
                }
            }

            Spacer(minLength: 0)
        }
        .padding(22)
        .frame(width: 480)
        .frame(minHeight: 410, maxHeight: 520)
        .background(MacShuxiTheme.canvas)
    }

    private func fieldRow<Content: View>(_ label: String, @ViewBuilder content: () -> Content) -> some View {
        HStack(alignment: .center, spacing: 12) {
            Text(label)
                .font(.system(size: 12.5, weight: .medium))
                .foregroundStyle(MacShuxiTheme.labelSecondary)
                .frame(width: 64, alignment: .trailing)
            content()
        }
    }

    private func pickCoverFromFinder() {
        let panel = NSOpenPanel()
        panel.allowedContentTypes = [.jpeg, .png, .webP, .heic]
        panel.allowsMultipleSelection = false
        panel.canChooseDirectories = false
        guard panel.runModal() == .OK, let url = panel.url,
              let raw = try? Data(contentsOf: url),
              let img = ComicDownsampler.decode(data: raw, maxPixelDimension: 1000),
              let jpeg = Self.encodeJPEG(img) else {
            return
        }
        previewCover = img
        pickedCoverData = jpeg
    }

    private func save() async {
        saving = true
        defer { saving = false }
        let tags = tagsText
            .components(separatedBy: CharacterSet(charactersIn: " ,，、"))
            .map { $0.trimmingCharacters(in: .whitespacesAndNewlines) }
            .filter { !$0.isEmpty }
        _ = await life.updateBookMetadata(
            bookId: book.id,
            title: title.trimmingCharacters(in: .whitespacesAndNewlines),
            authors: authors.trimmingCharacters(in: .whitespacesAndNewlines),
            readingStatus: status,
            shelfTags: tags
        )
        if let jpg = pickedCoverData {
            _ = await life.uploadBookCover(bookId: book.id, jpegData: jpg)
        }
        dismiss()
    }

    private static func encodeJPEG(_ image: NSImage) -> Data? {
        guard let cg = image.shuxiCGImage else { return nil }
        let rep = NSBitmapImageRep(cgImage: cg)
        return rep.representation(using: .jpeg, properties: [.compressionFactor: 0.86])
    }
}

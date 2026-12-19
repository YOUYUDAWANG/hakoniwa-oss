import SwiftUI

struct AtelierResultItem: Decodable, Identifiable, Equatable {
    var id: Int
    var workId: Int?
    var versionId: Int?
    var title: String
    var width: Int?
    var height: Int?
    var url: String

    enum CodingKeys: String, CodingKey {
        case id, workId, versionId, title, width, height, url
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = (try? c.decode(Int.self, forKey: .id)) ?? 0
        workId = try? c.decodeIfPresent(Int.self, forKey: .workId)
        versionId = try? c.decodeIfPresent(Int.self, forKey: .versionId)
        title = (try? c.decodeIfPresent(String.self, forKey: .title)) ?? ""
        width = try? c.decodeIfPresent(Int.self, forKey: .width)
        height = try? c.decodeIfPresent(Int.self, forKey: .height)
        let rawURL = (try? c.decodeIfPresent(String.self, forKey: .url)) ?? ""
        url = rawURL.isEmpty ? "/api/atelier/images/\(id)/image" : rawURL
    }

    init(id: Int, title: String = "", width: Int? = 1024, height: Int? = 1536, url: String? = nil) {
        self.id = id
        self.title = title
        self.width = width
        self.height = height
        self.url = url ?? "/api/atelier/images/\(id)/image"
    }

    var aspectRatio: CGFloat {
        guard let w = width, let h = height, w > 0, h > 0 else { return 0.75 }
        return max(0.42, min(1.8, CGFloat(w) / CGFloat(h)))
    }
}

struct AtelierResultsResponse: Decodable {
    var images: [AtelierResultItem]
}

/// PinPix 样板画桌浏览视图（双列紧凑无框图墙，点图即入原位沉浸全屏看图层，支持一键存相册做锁屏壁纸或带回对话继续改）。
struct AtelierSpaceView: View {
    @Environment(HakoniwaModel.self) private var life
    @Environment(\.hkPalette) private var palette
    @Environment(\.dismiss) private var dismiss
    var presentedAsSheet: Bool = false

    private let columns = [
        GridItem(.flexible(), spacing: 6),
        GridItem(.flexible(), spacing: 6),
    ]

    var body: some View {
        ScrollView(showsIndicators: false) {
            VStack(alignment: .leading, spacing: 14) {
                if let err = life.spaceErrors[.atelier], !err.isEmpty {
                    SpaceStatusBanner(message: err) {
                        Task { await life.loadSpace(.atelier, force: true) }
                    }
                }

                if life.atelierImages.isEmpty && life.spaceLoading.contains(.atelier) {
                    ProgressView()
                        .tint(palette.inkMuted)
                        .frame(maxWidth: .infinity, minHeight: 220)
                } else if life.atelierImages.isEmpty {
                    VStack(alignment: .leading, spacing: 8) {
                        Text("画桌里还没有画好的图")
                            .hkFont(16, .semibold)
                            .foregroundStyle(palette.inkPrimary)
                        Text("直接跟虹夏说想画什么或改哪张壁纸，画完就会出现在这里。")
                            .hkFont(14)
                            .foregroundStyle(palette.inkMuted)
                    }
                    .padding(.top, 24)
                } else {
                    LazyVGrid(columns: columns, spacing: 6) {
                        ForEach(life.atelierImages) { item in
                            AtelierTileView(item: item, onAskEdit: {
                                if presentedAsSheet { dismiss() }
                                Task {
                                    await life.askAboutSpace(
                                        .atelier,
                                        object: "atelier:\(item.id)",
                                        label: item.title.isEmpty ? "画桌 #\(item.id)" : item.title,
                                        prefill: "把画桌里这张图（/api/atelier/images/\(item.id)/image）改成："
                                    )
                                }
                            })
                        }
                    }
                }
            }
            .padding(.horizontal, 14)
            .padding(.top, 8)
            .padding(.bottom, 32)
        }
        .background(palette.canvas.ignoresSafeArea())
        .navigationTitle("画桌")
        .navigationBarTitleDisplayMode(.inline)
        .refreshable {
            await life.loadSpace(.atelier, force: true)
        }
        .task {
            await life.loadSpace(.atelier)
        }
    }
}

private struct AtelierTileView: View {
    @Environment(HakoniwaModel.self) private var life
    @Environment(\.hkPalette) private var palette
    let item: AtelierResultItem
    var onAskEdit: () -> Void

    @State private var image: UIImage?
    @State private var failed = false

    private var displayAspect: CGFloat {
        if let image, image.size.width > 0, image.size.height > 0 {
            return max(0.42, min(1.8, image.size.width / image.size.height))
        }
        return item.aspectRatio
    }

    var body: some View {
        Button {
            guard let image else { return }
            HibiHaptics.light()
            life.presentLightbox(image: image, title: item.title.isEmpty ? "画桌作品" : item.title, sourcePath: item.url)
        } label: {
            Color.clear
                .aspectRatio(displayAspect, contentMode: .fit)
                .overlay {
                    if let image {
                        Image(uiImage: image)
                            .resizable()
                            .scaledToFill()
                    } else if failed {
                        Image(systemName: "photo")
                            .foregroundStyle(palette.inkMuted)
                    } else {
                        ProgressView().controlSize(.small).tint(palette.inkMuted)
                    }
                }
                .clipped()
                .background(palette.surface)
                .clipShape(RoundedRectangle(cornerRadius: 12, style: .continuous))
                .contentShape(RoundedRectangle(cornerRadius: 12, style: .continuous))
        }
        .buttonStyle(HakoniwaPressStyle(scale: 0.98))
        .contextMenu {
            Button {
                onAskEdit()
            } label: {
                Label("拿这张让虹夏接着改", systemImage: "paintbrush")
            }
        }
        .task(id: item.url) {
            if let loaded = await life.loadAnyOwnImage(item.url) {
                image = loaded
            } else {
                failed = true
            }
        }
    }
}

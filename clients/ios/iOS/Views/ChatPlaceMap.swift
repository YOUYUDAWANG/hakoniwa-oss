import MapKit
import SwiftUI

struct ChatMapPoint: Decodable, Equatable, Identifiable {
    let id: String
    let name: String
    let lat: Double
    let lon: Double
    var primary: Bool?
    var address: String?
    var note: String?
    var coordinate: CLLocationCoordinate2D { .init(latitude: lat, longitude: lon) }
    var valid: Bool {
        !id.isEmpty && !name.isEmpty && abs(lat) <= 85 && abs(lon) <= 180 && (lat != 0 || lon != 0)
    }
    // 只给系统地图传终点。家和自己的位置都不进链接。
    var directions: URL? { URL(string: "https://maps.apple.com/?daddr=\(lat),\(lon)&dirflg=w") }

    func distance(from home: CLLocationCoordinate2D) -> String {
        let meters = CLLocation(latitude: lat, longitude: lon).distance(
            from: CLLocation(latitude: home.latitude, longitude: home.longitude)
        )
        return meters < 1000 ? "\(Int(meters.rounded())) 米" : String(format: "%.1f 公里", meters / 1000)
    }
}

struct ChatMapPlaces: Decodable, Equatable {
    let points: [ChatMapPoint]
    init(from decoder: Decoder) throws {
        // 旧消息里的异形字段不能让整段聊天解码失败。
        let raw = (try? [ChatMapPoint](from: decoder)) ?? []
        var seen: Set<String> = []
        points = raw.prefix(12).filter { $0.valid && seen.insert($0.id).inserted }
    }
}

struct ChatMapCard: Identifiable {
    let id: String
    let points: [ChatMapPoint]
    let subtitle: String?
    let showHome: Bool
}

extension ChatMessage {
    var placeMaps: [ChatMapCard] {
        guard role == "assistant", status == "done" else { return [] }
        return parts.enumerated().compactMap { index, part in
            guard part.type == "place_map", let points = part.places?.points, !points.isEmpty else { return nil }
            return ChatMapCard(id: "\(id)-\(index)", points: points, subtitle: part.subtitle, showHome: part.showHome != false)
        }
    }
}

struct HomeReference: Decodable {
    let available: Bool
    let lat: Double?
    let lon: Double?
    var estimated: Bool?
    var coordinate: CLLocationCoordinate2D? {
        guard available, let lat, let lon, abs(lat) <= 85, abs(lon) <= 180, lat != 0 || lon != 0 else { return nil }
        return .init(latitude: lat, longitude: lon)
    }

    // 本人在手机上标过的围栏中心比围栏内的定位估算更准。只在这台手机上使用。
    func resolved(with places: [SavedGeofencePlace]) -> Self {
        if coordinate != nil && estimated != true { return self }
        guard let home = places.first(where: { $0.name == "家" }) else { return self }
        let local = Self(available: true, lat: home.latitude, lon: home.longitude)
        return local.coordinate == nil ? self : local
    }
}

struct ChatPlaceMap: View {
    @Environment(HakoniwaModel.self) private var life
    @Environment(\.hkPalette) private var palette
    let card: ChatMapCard
    @State private var camera: MapCameraPosition = .automatic
    @State private var selected: String?
    @State private var expanded = false
    @State private var picking = false
    @State private var saved: HomeReference?
    @State private var temporary: CLLocationCoordinate2D?
    @State private var hidden = false
    @State private var saving = false
    @State private var failure = false
    @State private var confirm = false
    private static let savedHome = Notification.Name("ChatPlaceMap.savedHome")

    private var point: ChatMapPoint {
        card.points.first { $0.id == selected } ?? card.points.first { $0.primary == true } ?? card.points[0]
    }

    private var home: CLLocationCoordinate2D? {
        guard life.owner, card.showHome, !hidden else { return nil }
        return temporary ?? saved?.coordinate
    }

    var body: some View {
        content(large: false)
            .background(palette.surface, in: RoundedRectangle(cornerRadius: 18))
            .clipShape(RoundedRectangle(cornerRadius: 18))
            .sheet(isPresented: $expanded, onDismiss: { picking = false }) {
                content(large: true).background(palette.surface).presentationDragIndicator(.visible)
            }
            .task(id: life.owner) {
                saved = nil
                temporary = nil
                await refreshHome()
            }
            .onReceive(NotificationCenter.default.publisher(for: Self.savedHome)) { _ in
                Task { await refreshHome() }
            }
    }

    private func content(large: Bool) -> some View {
        VStack(alignment: .leading, spacing: 0) {
            if large {
                HStack {
                    Text(picking ? "在图上点一下家的位置" : point.name).font(.headline)
                    Spacer()
                    Button("完成") { expanded = false }
                }.padding()
            }
            MapReader { proxy in
                Map(position: $camera, interactionModes: [.pan, .zoom]) {
                    ForEach(card.points) { place in
                        Marker(place.name, coordinate: place.coordinate)
                            .tint(point.id == place.id ? .red : .orange)
                    }
                    if let home {
                        Marker(temporary == nil && saved?.estimated == true ? "家附近" : "家", systemImage: "house.fill", coordinate: home).tint(.blue)
                    }
                }
                .mapStyle(.standard(elevation: .flat))
                .onTapGesture { position in
                    guard large, picking, life.owner, let pin = proxy.convert(position, from: .local) else { return }
                    temporary = pin
                    hidden = false
                    picking = false
                    camera = .automatic
                }
                .overlay(alignment: .topTrailing) {
                    Button {
                        if large { camera = .automatic } else { expanded = true }
                    } label: {
                        Image(systemName: large ? "scope" : "arrow.up.left.and.arrow.down.right")
                            .frame(width: 42, height: 42).background(.regularMaterial, in: Circle())
                    }
                    .accessibilityLabel(large ? "查看全部地点" : "放大地图")
                    .padding(8)
                }
            }
            .frame(height: large ? nil : 220)
            .frame(maxWidth: .infinity, maxHeight: large ? .infinity : nil)

            VStack(alignment: .leading, spacing: 5) {
                if card.points.count > 1 {
                    ScrollView(.horizontal, showsIndicators: false) {
                        HStack {
                            ForEach(card.points) { p in
                                Button(p.name) {
                                    selected = p.id
                                    camera = .region(.init(center: p.coordinate, latitudinalMeters: 850, longitudinalMeters: 850))
                                }
                                .buttonStyle(.bordered)
                                .tint(p.id == point.id ? palette.accentText : palette.inkSecondary)
                            }
                        }
                    }
                } else if !large {
                    Text(point.name).hkFont(16, .semibold)
                }
                let detail = [point.address, point.note ?? card.subtitle].compactMap { $0 }.filter { !$0.isEmpty }
                if !detail.isEmpty {
                    Text(detail.joined(separator: " · ")).hkFont(13).foregroundStyle(palette.inkSecondary)
                }
                if let home {
                    Text("离家直线约 \(point.distance(from: home))").hkFont(14, .medium)
                }
                HStack(spacing: 16) {
                    if let url = point.directions {
                        Link(destination: url) { Label("步行导航", systemImage: "arrow.triangle.turn.up.right.diamond.fill") }
                    }
                    Spacer(minLength: 4)
                    if life.owner, card.showHome, let saved {
                        if temporary != nil {
                            Button("清除") { temporary = nil; camera = .automatic }.disabled(saving)
                            Button("存为家") { confirm = true }.disabled(saving)
                        } else if saved.coordinate != nil {
                            if large && saved.estimated == true {
                                Button(picking ? "取消校正" : "校正位置") { picking.toggle() }
                            }
                            Button(hidden ? "显示家" : "隐藏家") { hidden.toggle(); camera = .automatic }
                        } else {
                            Button(picking && large ? "取消标记" : "标出家") {
                                picking.toggle()
                                expanded = true
                            }
                        }
                    }
                }
                .hkFont(15, .medium).frame(minHeight: 42).foregroundStyle(palette.accentText)
                .confirmationDialog("保存为箱庭里的家？以后地点卡也会显示它。", isPresented: $confirm, titleVisibility: .visible) {
                    Button("保存为家") { Task { await saveHome() } }
                    Button("仅本次显示", role: .cancel) {}
                }
                if failure { Text("保存失败，只在这张图上显示。").hkFont(13).foregroundStyle(palette.coral) }
            }.padding(.horizontal, 14).padding(.top, 10).padding(.bottom, 5)
        }
        .buttonStyle(.plain)
        .foregroundStyle(palette.inkPrimary)
    }

    private func refreshHome() async {
        guard life.owner, card.showHome, let client = life.client else { return }
        let epoch = life.authEpoch
        let ref = try? await client.get("api/map/home-ref", as: HomeReference.self, owner: true)
        guard !Task.isCancelled, life.owner, life.client === client, life.authEpoch == epoch else { return }
        saved = ref?.resolved(with: ChargingFlushAndGeofence.shared.places)
        if saved?.coordinate != nil { temporary = nil; picking = false; camera = .automatic }
    }

    private func saveHome() async {
        guard life.owner, card.showHome, saved?.available == false || saved?.estimated == true, !saving,
              let client = life.client, let pin = temporary else { return }
        let epoch = life.authEpoch
        saving = true
        failure = false
        defer { saving = false }
        do {
            try await client.postVoid("api/space/review/place-anchors", json: [
                "name": "家", "lat": pin.latitude, "lon": pin.longitude, "is_home": true
            ], owner: true)
            guard life.owner, life.client === client, life.authEpoch == epoch else { return }
            NotificationCenter.default.post(name: Self.savedHome, object: nil)
        } catch { failure = true }
    }
}

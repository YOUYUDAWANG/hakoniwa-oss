import CoreLocation
import Foundation
import Photos

/// 相册新增快照采集：只读元数据（绝不读取或上传原图字节），对齐后端 `@rule("iphone", "photos")`。
struct PhotoAssetDescriptor: Equatable {
    var localIdentifier: String
    var creationDate: Date
    var modificationDate: Date?
    var addedDate: Date?
    var isVideo: Bool
    var isLivePhoto: Bool
    var latitude: Double?
    var longitude: Double?
    var isFavorite: Bool
    var duration: Double
    var pixelWidth: Int
    var pixelHeight: Int
    var uti: String?
}

struct PhotoIngestEnvelope: Encodable, Equatable {
    struct Payload: Encodable, Equatable {
        let library: String
        let items: [Item]
    }

    struct Item: Codable, Equatable {
        let uuid: String
        let taken_at: String
        let tz_offset: Int
        let kind: String
        let live: Bool
        let added_at: String
        let modified_at: String
        let lat: Double?
        let lon: Double?
        let favorite: Bool
        let duration: Double
        let width: Int
        let height: Int
        let uti: String?
    }

    let source: String
    let kind: String
    let urgency: String
    let external_id: String
    let payload: Payload
}

enum PhotoSyncStatus {
    static let cursorKey = "photos.lastCreatedAt"
    static let cursorUUIDsKey = "photos.lastCreatedUUIDs"
    static let lastSyncKey = "photos.lastSyncAt"
    static let totalPushedKey = "photos.totalPushed"
    static let lastErrorKey = "photos.lastError"

    static var authStatus: PHAuthorizationStatus {
        PHPhotoLibrary.authorizationStatus(for: .readWrite)
    }

    static var isAuthorized: Bool {
        let s = authStatus
        return s == .authorized || s == .limited
    }

    static var lastSyncAt: Date? {
        UserDefaults.standard.object(forKey: lastSyncKey) as? Date
    }

    static var totalPushed: Int {
        UserDefaults.standard.integer(forKey: totalPushedKey)
    }

    static var lastError: String? {
        UserDefaults.standard.string(forKey: lastErrorKey)
    }
}

final class PhotoSync: NSObject, PHPhotoLibraryChangeObserver {
    static let shared = PhotoSync()
    static let batchSize = 100                  // ≤ 150 条且单包稳稳小于后端 64KB 上限
    static let throttleInterval: TimeInterval = 300
    static let initialLookbackDays: TimeInterval = 7 * 86400

    private let defaults: UserDefaults
    private let gate = PhotoSyncGate()
    private var observerRegistered = false

    init(defaults: UserDefaults = .standard) {
        self.defaults = defaults
        super.init()
    }

    func registerObserverIfAuthorized() {
        guard !observerRegistered, PhotoSyncStatus.isAuthorized else { return }
        observerRegistered = true
        PHPhotoLibrary.shared().register(self)
    }

    func unregisterObserver() {
        guard observerRegistered else { return }
        observerRegistered = false
        PHPhotoLibrary.shared().unregisterChangeObserver(self)
    }

    func requestAuthorization() async -> PHAuthorizationStatus {
        let status = await PHPhotoLibrary.requestAuthorization(for: .readWrite)
        if status == .authorized || status == .limited {
            registerObserverIfAuthorized()
        }
        return status
    }

    func photoLibraryDidChange(_ changeInstance: PHChange) {
        guard UserDefaults.standard.object(forKey: "photosOn") as? Bool ?? true else { return }
        Task {
            guard let api = APIClient.saved() else { return }
            _ = await sync(api: api, force: false)
        }
    }

    // MARK: - 纯映射与分批打包（方便单测直接验证后端契约）

    static func mapItem(_ desc: PhotoAssetDescriptor, tz: TimeZone = .current) -> PhotoIngestEnvelope.Item {
        let takenISO = TimeFmt.iso(desc.creationDate, tz: tz)
        let addedISO = TimeFmt.iso(desc.addedDate ?? desc.creationDate, tz: tz)
        let modISO = TimeFmt.iso(desc.modificationDate ?? desc.creationDate, tz: tz)
        let roundedDuration = desc.isVideo ? ((desc.duration * 100).rounded() / 100) : 0.0
        return PhotoIngestEnvelope.Item(
            uuid: desc.localIdentifier,
            taken_at: takenISO,
            tz_offset: tz.secondsFromGMT(for: desc.creationDate),
            kind: desc.isVideo ? "video" : "photo",
            live: desc.isLivePhoto,
            added_at: addedISO,
            modified_at: modISO,
            lat: desc.latitude,
            lon: desc.longitude,
            favorite: desc.isFavorite,
            duration: roundedDuration,
            width: desc.pixelWidth,
            height: desc.pixelHeight,
            uti: desc.uti
        )
    }

    static func makeEnvelopes(from descriptors: [PhotoAssetDescriptor], batchSize: Int = PhotoSync.batchSize, tz: TimeZone = .current) -> [PhotoIngestEnvelope] {
        let clampedBatch = max(1, min(batchSize, 150))
        guard !descriptors.isEmpty else { return [] }
        var result: [PhotoIngestEnvelope] = []
        for start in stride(from: 0, to: descriptors.count, by: clampedBatch) {
            let slice = Array(descriptors[start..<min(start + clampedBatch, descriptors.count)])
            let items = slice.map { mapItem($0, tz: tz) }
            let lastUUID = slice.last?.localIdentifier ?? "batch"
            let extID = "photos:\(lastUUID):\(items.count)"
            result.append(PhotoIngestEnvelope(
                source: "iphone",
                kind: "photos",
                urgency: "quiet",
                external_id: extID,
                payload: .init(library: "iphone", items: items)
            ))
        }
        return result
    }

    // MARK: - 增量游标同步

    @discardableResult
    func sync(api: APIClient, force: Bool = false, now: Date = Date()) async -> Int {
        guard PhotoSyncStatus.isAuthorized else { return 0 }
        registerObserverIfAuthorized()
        if !force, let last = defaults.object(forKey: PhotoSyncStatus.lastSyncKey) as? Date,
           now.timeIntervalSince(last) < Self.throttleInterval {
            return 0
        }
        guard await gate.enter() else { return 0 }

        var cursorDate = (defaults.object(forKey: PhotoSyncStatus.cursorKey) as? Date)
            ?? now.addingTimeInterval(-Self.initialLookbackDays)
        var seenAtCursor = Set(defaults.stringArray(forKey: PhotoSyncStatus.cursorUUIDsKey) ?? [])

        let pending = fetchNewDescriptors(since: cursorDate, seenAtCursor: seenAtCursor)
        if pending.isEmpty {
            defaults.set(now, forKey: PhotoSyncStatus.lastSyncKey)
            defaults.removeObject(forKey: PhotoSyncStatus.lastErrorKey)
            await gate.leave()
            return 0
        }

        var pushed = 0
        let clampedBatch = min(Self.batchSize, 150)
        for start in stride(from: 0, to: pending.count, by: clampedBatch) {
            let slice = Array(pending[start..<min(start + clampedBatch, pending.count)])
            guard let envelope = Self.makeEnvelopes(from: slice, batchSize: clampedBatch).first else { continue }
            do {
                try await api.post("api/ingest", envelope)
                pushed += slice.count
                advanceCursor(with: slice, previousCursor: cursorDate, previousSeen: seenAtCursor)
                cursorDate = (defaults.object(forKey: PhotoSyncStatus.cursorKey) as? Date) ?? cursorDate
                seenAtCursor = Set(defaults.stringArray(forKey: PhotoSyncStatus.cursorUUIDsKey) ?? [])
                let prevTotal = defaults.integer(forKey: PhotoSyncStatus.totalPushedKey)
                defaults.set(prevTotal + slice.count, forKey: PhotoSyncStatus.totalPushedKey)
            } catch {
                defaults.set(error.localizedDescription, forKey: PhotoSyncStatus.lastErrorKey)
                await gate.leave()
                return pushed
            }
        }

        defaults.set(now, forKey: PhotoSyncStatus.lastSyncKey)
        defaults.removeObject(forKey: PhotoSyncStatus.lastErrorKey)
        await gate.leave()
        return pushed
    }

    private func fetchNewDescriptors(since cursorDate: Date, seenAtCursor: Set<String>) -> [PhotoAssetDescriptor] {
        let opts = PHFetchOptions()
        opts.predicate = NSPredicate(
            format: "(mediaType == %d || mediaType == %d) && creationDate >= %@",
            PHAssetMediaType.image.rawValue,
            PHAssetMediaType.video.rawValue,
            cursorDate as NSDate
        )
        opts.sortDescriptors = [NSSortDescriptor(key: "creationDate", ascending: true)]
        let result = PHAsset.fetchAssets(with: opts)
        guard result.count > 0 else { return [] }

        var list: [PhotoAssetDescriptor] = []
        result.enumerateObjects { asset, _, _ in
            guard let created = asset.creationDate else { return }
            if abs(created.timeIntervalSince(cursorDate)) < 0.001 && seenAtCursor.contains(asset.localIdentifier) {
                return
            }
            let loc = asset.location
            let validCoord = loc.map { CLLocationCoordinate2DIsValid($0.coordinate) } ?? false
            let uti = PHAssetResource.assetResources(for: asset).first?.uniformTypeIdentifier
            list.append(PhotoAssetDescriptor(
                localIdentifier: asset.localIdentifier,
                creationDate: created,
                modificationDate: asset.modificationDate,
                addedDate: created,
                isVideo: asset.mediaType == .video,
                isLivePhoto: asset.mediaSubtypes.contains(.photoLive),
                latitude: validCoord ? loc?.coordinate.latitude : nil,
                longitude: validCoord ? loc?.coordinate.longitude : nil,
                isFavorite: asset.isFavorite,
                duration: asset.duration,
                pixelWidth: asset.pixelWidth,
                pixelHeight: asset.pixelHeight,
                uti: uti
            ))
        }
        return list
    }

    private func advanceCursor(with slice: [PhotoAssetDescriptor], previousCursor: Date, previousSeen: Set<String>) {
        guard let last = slice.last else { return }
        let lastTime = last.creationDate
        var sameMomentIDs = Set(slice.filter { abs($0.creationDate.timeIntervalSince(lastTime)) < 0.001 }.map(\.localIdentifier))
        if abs(lastTime.timeIntervalSince(previousCursor)) < 0.001 {
            sameMomentIDs.formUnion(previousSeen)
        }
        defaults.set(lastTime, forKey: PhotoSyncStatus.cursorKey)
        defaults.set(Array(sameMomentIDs.prefix(100)), forKey: PhotoSyncStatus.cursorUUIDsKey)
    }
}

private actor PhotoSyncGate {
    private var running = false
    func enter() -> Bool {
        if running { return false }
        running = true
        return true
    }
    func leave() { running = false }
}

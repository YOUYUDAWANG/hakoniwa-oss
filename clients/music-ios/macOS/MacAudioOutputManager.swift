import CoreAudio
import Foundation
import Observation

/// Pure value model describing a macOS CoreAudio output device.
struct MacAudioOutputDevice: Identifiable, Equatable, Hashable, Sendable {
    let id: AudioDeviceID
    let uid: String
    let name: String
    let transportType: UInt32
    let isDefault: Bool
    /// Optional 4CC data source (e.g. `'hdpn'` headphones vs `'ispk'` built-in speakers).
    let dataSource: UInt32?

    static let headphoneDataSource: UInt32 = 0x6864_706E // 'hdpn'
    static let internalSpeakerDataSource: UInt32 = 0x6973_706B // 'ispk'

    var isHeadphoneLike: Bool {
        if dataSource == Self.headphoneDataSource { return true }
        let lower = name.lowercased()
        if lower.contains("headphone") || lower.contains("airpods") || lower.contains("earpods")
            || lower.contains("buds") || lower.contains("耳机") || lower.contains("耳麦") {
            return true
        }
        return transportType == kAudioDeviceTransportTypeBluetooth
            || transportType == kAudioDeviceTransportTypeBluetoothLE
    }

    var isRemovableExternal: Bool {
        if isHeadphoneLike { return true }
        switch transportType {
        case kAudioDeviceTransportTypeBluetooth,
             kAudioDeviceTransportTypeBluetoothLE,
             kAudioDeviceTransportTypeUSB,
             kAudioDeviceTransportTypeAirPlay,
             kAudioDeviceTransportTypeFireWire,
             kAudioDeviceTransportTypeThunderbolt,
             kAudioDeviceTransportTypeHDMI,
             kAudioDeviceTransportTypeDisplayPort:
            return true
        default:
            return false
        }
    }

    var isBuiltInSpeaker: Bool {
        if dataSource == Self.internalSpeakerDataSource { return true }
        if transportType == kAudioDeviceTransportTypeBuiltIn && !isHeadphoneLike {
            return true
        }
        return false
    }

    var symbolName: String {
        if isHeadphoneLike {
            let lower = name.lowercased()
            if lower.contains("airpods") { return "airpodspro" }
            return "headphones"
        }
        switch transportType {
        case kAudioDeviceTransportTypeAirPlay:
            return "airplayaudio"
        case kAudioDeviceTransportTypeBluetooth, kAudioDeviceTransportTypeBluetoothLE:
            return "headphones"
        case kAudioDeviceTransportTypeHDMI, kAudioDeviceTransportTypeDisplayPort:
            return "display"
        case kAudioDeviceTransportTypeUSB, kAudioDeviceTransportTypeThunderbolt:
            return "hifispeaker.fill"
        case kAudioDeviceTransportTypeBuiltIn:
            return "laptopcomputer"
        default:
            return "hifispeaker"
        }
    }
}

/// CoreAudio output device enumerator, app-scoped audio router (`AVPlayer.audioOutputDeviceUniqueID`),
/// and hardware-unplug auto-pause observer for macOS.
@MainActor
@Observable
final class MacAudioOutputManager {
    private(set) var devices: [MacAudioOutputDevice] = []
    /// Active output device currently used by Yinqi (either explicitly app-selected or system default).
    private(set) var currentDevice: MacAudioOutputDevice?
    /// Explicit per-app output device UID (`nil` means follow macOS system default without altering system audio).
    private(set) var selectedDeviceUID: String?
    var isFollowingSystemDefault: Bool { selectedDeviceUID == nil }

    @ObservationIgnored var onShouldAutoPause: (() -> Void)?
    @ObservationIgnored var onSelectAppOutputDeviceUID: ((String?) -> Void)?

    @ObservationIgnored private var isMonitoring = false
    @ObservationIgnored private var systemListenersInstalled = false
    @ObservationIgnored private var observedDeviceID: AudioDeviceID = 0
    @ObservationIgnored private var userInitiatedSwitchUntil: Date = .distantPast
    @ObservationIgnored private var devicesListenerBlock: AudioObjectPropertyListenerBlock?
    @ObservationIgnored private var defaultOutputListenerBlock: AudioObjectPropertyListenerBlock?
    @ObservationIgnored private var deviceDataSourceListenerBlock: AudioObjectPropertyListenerBlock?
    @ObservationIgnored private var deviceJackListenerBlock: AudioObjectPropertyListenerBlock?
    @ObservationIgnored private let callbackQueue = DispatchQueue(label: "org.hakoniwa.yinqi.mac-audio-output")

    init(autoStart: Bool = true) {
        if autoStart {
            refreshDevices(notifyAutoPause: false)
            startMonitoring()
        }
    }

    deinit {
        // CoreAudio listener teardown is thread-safe; clean up without touching MainActor state.
        let sysObj = AudioObjectID(kAudioObjectSystemObject)
        if let block = devicesListenerBlock {
            var addr = Self.systemAddress(kAudioHardwarePropertyDevices)
            AudioObjectRemovePropertyListenerBlock(sysObj, &addr, callbackQueue, block)
        }
        if let block = defaultOutputListenerBlock {
            var addr = Self.systemAddress(kAudioHardwarePropertyDefaultOutputDevice)
            AudioObjectRemovePropertyListenerBlock(sysObj, &addr, callbackQueue, block)
        }
        if observedDeviceID != 0 {
            if let block = deviceDataSourceListenerBlock {
                var addr = Self.outputDeviceAddress(kAudioDevicePropertyDataSource)
                AudioObjectRemovePropertyListenerBlock(observedDeviceID, &addr, callbackQueue, block)
            }
            if let block = deviceJackListenerBlock {
                var addr = Self.outputDeviceAddress(kAudioDevicePropertyJackIsConnected)
                AudioObjectRemovePropertyListenerBlock(observedDeviceID, &addr, callbackQueue, block)
            }
        }
    }

    /// Pure decision rule for whether an audio output transition represents an actual hardware unplug /
    /// route-loss event that should automatically pause playback (matching iOS `oldDeviceUnavailable` semantics).
    /// Manually switching output in macOS Control Center (e.g. DAC/AirPods -> Speakers while DAC/AirPods
    /// remain present in `currentDevices`) must NOT falsely trigger unplug auto-pause.
    nonisolated static func shouldAutoPauseOnOutputChange(
        previousDevice: MacAudioOutputDevice?,
        currentDevice: MacAudioOutputDevice?,
        previousDevices: [MacAudioOutputDevice],
        currentDevices: [MacAudioOutputDevice],
        isUserInitiatedSwitch: Bool
    ) -> Bool {
        guard !isUserInitiatedSwitch else { return false }
        guard let prev = previousDevice else { return false }

        // 1. Same device ID, but built-in 3.5mm jack switched from wired headphones ('hdpn') to internal speakers ('ispk').
        if let cur = currentDevice, cur.id == prev.id {
            if prev.dataSource == MacAudioOutputDevice.headphoneDataSource,
               cur.dataSource != MacAudioOutputDevice.headphoneDataSource {
                return true
            }
            if prev.isHeadphoneLike && !cur.isHeadphoneLike {
                return true
            }
            return false
        }

        // 2. Active output device physically vanished from `currentDevices` (Bluetooth/USB/DAC/External unplugged).
        let prevStillAvailable = currentDevices.contains(where: { $0.id == prev.id || $0.uid == prev.uid })
        if !prevStillAvailable {
            return true
        }

        return false
    }

    func startMonitoring() {
        guard !isMonitoring else { return }
        isMonitoring = true
        installSystemListeners()
        if let currentID = currentDevice?.id {
            installDeviceListeners(for: currentID)
        }
    }

    func isSelected(_ device: MacAudioOutputDevice) -> Bool {
        if let selectedDeviceUID {
            return device.uid == selectedDeviceUID
        }
        return device.isDefault
    }

    func refreshDevices(notifyAutoPause: Bool = true) {
        let prevDevices = devices
        let prevActive = currentDevice
        let enumerated = Self.enumerateOutputDevices()
        let systemDefault = enumerated.first(where: \.isDefault)

        let nextActive: MacAudioOutputDevice?
        if let pinnedUID = selectedDeviceUID {
            if let matched = enumerated.first(where: { $0.uid == pinnedUID }) {
                nextActive = matched
            } else {
                // App-pinned external device physically disconnected: revert AVPlayer to system default.
                selectedDeviceUID = nil
                onSelectAppOutputDeviceUID?(nil)
                nextActive = systemDefault
            }
        } else {
            nextActive = systemDefault
        }

        devices = enumerated
        currentDevice = nextActive

        if let nextID = nextActive?.id, nextID != observedDeviceID, isMonitoring {
            installDeviceListeners(for: nextID)
        }

        guard notifyAutoPause else { return }
        let userSwitch = Date() < userInitiatedSwitchUntil
        if Self.shouldAutoPauseOnOutputChange(
            previousDevice: prevActive,
            currentDevice: nextActive,
            previousDevices: prevDevices,
            currentDevices: enumerated,
            isUserInitiatedSwitch: userSwitch
        ) {
            onShouldAutoPause?()
        }
    }

    /// Routes ONLY Yinqi's playback (`AVPlayer.audioOutputDeviceUniqueID`) to the chosen device without
    /// hijacking macOS system-wide default output for alerts, calls, or other apps.
    @discardableResult
    func selectOutputDevice(_ deviceID: AudioDeviceID) -> Bool {
        guard let target = devices.first(where: { $0.id == deviceID }) else { return false }
        userInitiatedSwitchUntil = Date().addingTimeInterval(2.5)
        selectedDeviceUID = target.uid
        currentDevice = target
        if isMonitoring, target.id != observedDeviceID {
            installDeviceListeners(for: target.id)
        }
        onSelectAppOutputDeviceUID?(target.uid)
        return true
    }

    /// Reverts Yinqi to follow macOS system default output (`AVPlayer.audioOutputDeviceUniqueID = nil`).
    func selectSystemDefaultOutput() {
        userInitiatedSwitchUntil = Date().addingTimeInterval(2.5)
        selectedDeviceUID = nil
        onSelectAppOutputDeviceUID?(nil)
        refreshDevices(notifyAutoPause: false)
    }

    /// Explicitly sets macOS system-wide default output device (only when explicitly requested by user).
    @discardableResult
    func setSystemDefaultOutputDevice(_ deviceID: AudioDeviceID) -> Bool {
        guard devices.contains(where: { $0.id == deviceID }) else { return false }
        userInitiatedSwitchUntil = Date().addingTimeInterval(2.5)
        var mutableID = deviceID
        var address = Self.systemAddress(kAudioHardwarePropertyDefaultOutputDevice)
        let status = AudioObjectSetPropertyData(
            AudioObjectID(kAudioObjectSystemObject),
            &address,
            0,
            nil,
            UInt32(MemoryLayout<AudioDeviceID>.size),
            &mutableID
        )
        if status == noErr {
            selectedDeviceUID = nil
            onSelectAppOutputDeviceUID?(nil)
            refreshDevices(notifyAutoPause: false)
            return true
        }
        return false
    }

    // MARK: - CoreAudio Listeners

    private func installSystemListeners() {
        guard !systemListenersInstalled else { return }
        systemListenersInstalled = true
        let sysObj = AudioObjectID(kAudioObjectSystemObject)

        let devBlock: AudioObjectPropertyListenerBlock = { [weak self] _, _ in
            Task { @MainActor in self?.refreshDevices(notifyAutoPause: true) }
        }
        var devAddr = Self.systemAddress(kAudioHardwarePropertyDevices)
        if AudioObjectAddPropertyListenerBlock(sysObj, &devAddr, callbackQueue, devBlock) == noErr {
            devicesListenerBlock = devBlock
        }

        let defBlock: AudioObjectPropertyListenerBlock = { [weak self] _, _ in
            Task { @MainActor in self?.refreshDevices(notifyAutoPause: true) }
        }
        var defAddr = Self.systemAddress(kAudioHardwarePropertyDefaultOutputDevice)
        if AudioObjectAddPropertyListenerBlock(sysObj, &defAddr, callbackQueue, defBlock) == noErr {
            defaultOutputListenerBlock = defBlock
        }
    }

    private func installDeviceListeners(for deviceID: AudioDeviceID) {
        removeDeviceListeners()
        guard deviceID != 0 else { return }
        observedDeviceID = deviceID

        var dsAddr = Self.outputDeviceAddress(kAudioDevicePropertyDataSource)
        if AudioObjectHasProperty(deviceID, &dsAddr) {
            let dsBlock: AudioObjectPropertyListenerBlock = { [weak self] _, _ in
                Task { @MainActor in self?.refreshDevices(notifyAutoPause: true) }
            }
            if AudioObjectAddPropertyListenerBlock(deviceID, &dsAddr, callbackQueue, dsBlock) == noErr {
                deviceDataSourceListenerBlock = dsBlock
            }
        }

        var jackAddr = Self.outputDeviceAddress(kAudioDevicePropertyJackIsConnected)
        if AudioObjectHasProperty(deviceID, &jackAddr) {
            let jackBlock: AudioObjectPropertyListenerBlock = { [weak self] _, _ in
                Task { @MainActor in self?.refreshDevices(notifyAutoPause: true) }
            }
            if AudioObjectAddPropertyListenerBlock(deviceID, &jackAddr, callbackQueue, jackBlock) == noErr {
                deviceJackListenerBlock = jackBlock
            }
        }
    }

    private func removeDeviceListeners() {
        guard observedDeviceID != 0 else { return }
        if let block = deviceDataSourceListenerBlock {
            var addr = Self.outputDeviceAddress(kAudioDevicePropertyDataSource)
            AudioObjectRemovePropertyListenerBlock(observedDeviceID, &addr, callbackQueue, block)
            deviceDataSourceListenerBlock = nil
        }
        if let block = deviceJackListenerBlock {
            var addr = Self.outputDeviceAddress(kAudioDevicePropertyJackIsConnected)
            AudioObjectRemovePropertyListenerBlock(observedDeviceID, &addr, callbackQueue, block)
            deviceJackListenerBlock = nil
        }
        observedDeviceID = 0
    }

    // MARK: - CoreAudio Enumeration

    nonisolated static func enumerateOutputDevices() -> [MacAudioOutputDevice] {
        let sysObj = AudioObjectID(kAudioObjectSystemObject)
        let defaultID = defaultOutputDeviceID()

        var address = systemAddress(kAudioHardwarePropertyDevices)
        var size: UInt32 = 0
        guard AudioObjectGetPropertyDataSize(sysObj, &address, 0, nil, &size) == noErr, size > 0 else {
            return []
        }
        let count = Int(size) / MemoryLayout<AudioDeviceID>.size
        var ids = Array(repeating: AudioDeviceID(0), count: count)
        guard AudioObjectGetPropertyData(sysObj, &address, 0, nil, &size, &ids) == noErr else {
            return []
        }

        var result: [MacAudioOutputDevice] = []
        result.reserveCapacity(ids.count)
        for deviceID in ids {
            guard outputChannelCount(deviceID: deviceID) > 0 else { continue }
            guard isDeviceAlive(deviceID: deviceID) else { continue }
            let name = stringProperty(objectID: deviceID, selector: kAudioObjectPropertyName) ?? "音频设备 \(deviceID)"
            let uid = stringProperty(objectID: deviceID, selector: kAudioDevicePropertyDeviceUID) ?? String(deviceID)
            let transport = uint32Property(objectID: deviceID, selector: kAudioDevicePropertyTransportType) ?? 0
            let dataSource = uint32Property(
                objectID: deviceID,
                selector: kAudioDevicePropertyDataSource,
                scope: kAudioDevicePropertyScopeOutput
            )
            result.append(MacAudioOutputDevice(
                id: deviceID,
                uid: uid,
                name: name,
                transportType: transport,
                isDefault: deviceID == defaultID,
                dataSource: dataSource
            ))
        }
        return result.sorted { lhs, rhs in
            if lhs.isDefault != rhs.isDefault { return lhs.isDefault }
            return lhs.name.localizedCaseInsensitiveCompare(rhs.name) == .orderedAscending
        }
    }

    private nonisolated static func defaultOutputDeviceID() -> AudioDeviceID {
        var deviceID: AudioDeviceID = 0
        var size = UInt32(MemoryLayout<AudioDeviceID>.size)
        var address = systemAddress(kAudioHardwarePropertyDefaultOutputDevice)
        let status = AudioObjectGetPropertyData(AudioObjectID(kAudioObjectSystemObject), &address, 0, nil, &size, &deviceID)
        return status == noErr ? deviceID : 0
    }

    private nonisolated static func outputChannelCount(deviceID: AudioDeviceID) -> Int {
        var address = outputDeviceAddress(kAudioDevicePropertyStreamConfiguration)
        var size: UInt32 = 0
        guard AudioObjectGetPropertyDataSize(deviceID, &address, 0, nil, &size) == noErr, size > 0 else {
            return 0
        }
        let raw = UnsafeMutableRawPointer.allocate(byteCount: Int(size), alignment: MemoryLayout<AudioBufferList>.alignment)
        defer { raw.deallocate() }
        let bufferListPtr = raw.assumingMemoryBound(to: AudioBufferList.self)
        guard AudioObjectGetPropertyData(deviceID, &address, 0, nil, &size, bufferListPtr) == noErr else {
            return 0
        }
        let buffers = UnsafeMutableAudioBufferListPointer(bufferListPtr)
        return buffers.reduce(0) { $0 + Int($1.mNumberChannels) }
    }

    private nonisolated static func isDeviceAlive(deviceID: AudioDeviceID) -> Bool {
        guard let alive = uint32Property(objectID: deviceID, selector: kAudioDevicePropertyDeviceIsAlive) else {
            return true
        }
        return alive != 0
    }

    private nonisolated static func uint32Property(
        objectID: AudioObjectID,
        selector: AudioObjectPropertySelector,
        scope: AudioObjectPropertyScope = kAudioObjectPropertyScopeGlobal
    ) -> UInt32? {
        var address = AudioObjectPropertyAddress(
            mSelector: selector,
            mScope: scope,
            mElement: kAudioObjectPropertyElementMain
        )
        guard AudioObjectHasProperty(objectID, &address) else { return nil }
        var value: UInt32 = 0
        var size = UInt32(MemoryLayout<UInt32>.size)
        let status = AudioObjectGetPropertyData(objectID, &address, 0, nil, &size, &value)
        return status == noErr ? value : nil
    }

    private nonisolated static func stringProperty(
        objectID: AudioObjectID,
        selector: AudioObjectPropertySelector,
        scope: AudioObjectPropertyScope = kAudioObjectPropertyScopeGlobal
    ) -> String? {
        var address = AudioObjectPropertyAddress(
            mSelector: selector,
            mScope: scope,
            mElement: kAudioObjectPropertyElementMain
        )
        guard AudioObjectHasProperty(objectID, &address) else { return nil }
        var cfString: Unmanaged<CFString>?
        var size = UInt32(MemoryLayout<Unmanaged<CFString>?>.size)
        let status = AudioObjectGetPropertyData(objectID, &address, 0, nil, &size, &cfString)
        guard status == noErr, let unmanaged = cfString else { return nil }
        return unmanaged.takeRetainedValue() as String
    }

    private nonisolated static func systemAddress(_ selector: AudioObjectPropertySelector) -> AudioObjectPropertyAddress {
        AudioObjectPropertyAddress(
            mSelector: selector,
            mScope: kAudioObjectPropertyScopeGlobal,
            mElement: kAudioObjectPropertyElementMain
        )
    }

    private nonisolated static func outputDeviceAddress(_ selector: AudioObjectPropertySelector) -> AudioObjectPropertyAddress {
        AudioObjectPropertyAddress(
            mSelector: selector,
            mScope: kAudioDevicePropertyScopeOutput,
            mElement: kAudioObjectPropertyElementMain
        )
    }
}

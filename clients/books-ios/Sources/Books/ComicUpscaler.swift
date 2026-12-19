import Accelerate
import CoreImage
import CoreML
#if os(macOS)
import AppKit
#else
import UIKit
#endif
import Vision

protocol ComicImageProcessingModel: Sendable {
    func process(_ image: CGImage) async -> CGImage?
}

struct ComicUpscaleModelInfo: Codable, Hashable, Identifiable, Sendable {
    var name: String
    var info: String?
    var tags: [String]
    var type: String
    var file: String
    var size: Int?
    var inputName: String
    var outputName: String
    var blockSize: Int
    var shrinkSize: Int
    var scale: Int
    var tileOverlap: Int

    var id: String { fileName }
    var fileName: String { (file as NSString).lastPathComponent }

    static let builtInWaifu2x = ComicUpscaleModelInfo(
        name: "waifu2x (快速 2x 去噪)",
        info: "轻量漫画/插画 2× 锐化模型（约 1.1 MB）",
        tags: ["2x", "noise0", "fast"],
        type: "multiarray",
        file: "models/waifu2x_photo_noise0_scale2x.mlmodel",
        size: 1_106_111,
        inputName: "input",
        outputName: "output",
        blockSize: 156,
        shrinkSize: 7,
        scale: 2,
        tileOverlap: 0
    )

    static let builtInRealESRGAN = ComicUpscaleModelInfo(
        name: "Real-ESRGAN (精细 2x)",
        info: "高精度彩漫/写实细节 2× 放大模型（约 34 MB）",
        tags: ["2x"],
        type: "multiarray",
        file: "models/RealESRGAN_x2plus.mlpackage",
        size: 34_115_143,
        inputName: "input",
        outputName: "output",
        blockSize: 256,
        shrinkSize: 0,
        scale: 2,
        tileOverlap: 16
    )
}

@Observable
@MainActor
final class ComicUpscaleStatus {
    static let shared = ComicUpscaleStatus()
    var enabled: Bool = UserDefaults.standard.bool(forKey: "hk.comic.upscale.enabled") {
        didSet { UserDefaults.standard.set(enabled, forKey: "hk.comic.upscale.enabled") }
    }
    var selectedModelFile: String = UserDefaults.standard.string(forKey: "hk.comic.upscale.model")
        ?? ComicUpscaleModelInfo.builtInWaifu2x.fileName {
        didSet { UserDefaults.standard.set(selectedModelFile, forKey: "hk.comic.upscale.model") }
    }
    var installedFiles: Set<String> = []
    var downloading = false
    var statusText = ""

    func refresh() async {
        installedFiles = await ComicUpscaleModelManager.shared.installedFileNames()
    }

    var isSelectedInstalled: Bool {
        installedFiles.contains(selectedModelFile)
    }

    func downloadBuiltInWaifu2x() async {
        guard !downloading else { return }
        downloading = true
        statusText = "正在下载超分模型 (1.1 MB)…"
        defer { downloading = false }
        do {
            try await ComicUpscaleModelManager.shared.downloadModel(ComicUpscaleModelInfo.builtInWaifu2x)
            selectedModelFile = ComicUpscaleModelInfo.builtInWaifu2x.fileName
            await refresh()
            enabled = true
            statusText = "超分模型已就绪"
        } catch {
            statusText = "下载失败：\(error.localizedDescription)"
        }
    }

    func removeInstalled() async {
        await ComicUpscaleModelManager.shared.removeModel(fileName: selectedModelFile)
        enabled = false
        await refresh()
        statusText = "已清理超分模型"
    }
}

actor ComicUpscaleModelManager {
    static let shared = ComicUpscaleModelManager()
    private static let baseURL = URL(string: "https://upscale.aidoku.app/")!
    private var loadedModels: [String: any ComicImageProcessingModel] = [:]

    private func modelsDir() throws -> URL {
        let dir = BookLocalStore.shared.root.appendingPathComponent("UpscaleModels", isDirectory: true)
        if !FileManager.default.fileExists(atPath: dir.path) {
            try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
            BookLocalStore.excludeFromBackup(dir)
        }
        return dir
    }

    func installedFileNames() -> Set<String> {
        guard let dir = try? modelsDir(),
              let items = try? FileManager.default.contentsOfDirectory(atPath: dir.path) else {
            return []
        }
        return Set(items.filter { $0.hasSuffix(".mlmodelc") }.map { ($0 as NSString).deletingPathExtension })
    }

    func downloadModel(_ info: ComicUpscaleModelInfo) async throws {
        let dir = try modelsDir()
        let srcURL = URL(string: info.file, relativeTo: Self.baseURL)!
        let compiledDest = dir.appendingPathComponent(info.fileName + ".mlmodelc")
        let metaDest = dir.appendingPathComponent(info.fileName + ".json")

        let tempFile = dir.appendingPathComponent(info.fileName + ".download")
        let tempExtract = dir.appendingPathComponent(info.fileName + ".pkg")
        defer {
            try? FileManager.default.removeItem(at: tempFile)
            try? FileManager.default.removeItem(at: tempExtract)
        }

        let dlURL = info.fileName.hasSuffix(".mlpackage") ? srcURL.appendingPathExtension("zip") : srcURL
        let (data, resp) = try await URLSession.shared.data(from: dlURL)
        guard let http = resp as? HTTPURLResponse, (200..<300).contains(http.statusCode), data.count > 1024 else {
            throw NSError(domain: "ComicUpscaler", code: 1, userInfo: [NSLocalizedDescriptionKey: "模型下载响应异常"])
        }
        try data.write(to: tempFile, options: .atomic)

        let modelInputURL: URL
        if info.fileName.hasSuffix(".mlpackage") {
            guard let archive = BookEpubStreamArchive.open(fileURL: tempFile) else {
                throw NSError(domain: "ComicUpscaler", code: 2, userInfo: [NSLocalizedDescriptionKey: "压缩模型解析失败"])
            }
            try FileManager.default.createDirectory(at: tempExtract, withIntermediateDirectories: true)
            for name in archive.entryList where !name.hasSuffix("/") {
                guard let payload = archive.readEntry(named: name) else { continue }
                let dest = tempExtract.appendingPathComponent(name)
                try FileManager.default.createDirectory(at: dest.deletingLastPathComponent(), withIntermediateDirectories: true)
                try payload.write(to: dest)
            }
            let pkg = tempExtract.appendingPathComponent(info.fileName)
            modelInputURL = FileManager.default.fileExists(atPath: pkg.path) ? pkg : tempExtract
        } else {
            modelInputURL = tempFile
        }

        let tmpCompiled = try await MLModel.compileModel(at: modelInputURL)
        if FileManager.default.fileExists(atPath: compiledDest.path) {
            try FileManager.default.removeItem(at: compiledDest)
        }
        try FileManager.default.moveItem(at: tmpCompiled, to: compiledDest)
        BookLocalStore.excludeFromBackup(compiledDest)

        let metaData = try JSONEncoder().encode(info)
        try metaData.write(to: metaDest, options: .atomic)
        loadedModels[info.fileName] = nil
    }

    func removeModel(fileName: String) {
        guard let dir = try? modelsDir() else { return }
        try? FileManager.default.removeItem(at: dir.appendingPathComponent(fileName + ".mlmodelc"))
        try? FileManager.default.removeItem(at: dir.appendingPathComponent(fileName + ".json"))
        loadedModels[fileName] = nil
    }

    func upscaleIfNeeded(_ image: ShuxiImage, modelFileName: String) async -> ShuxiImage? {
        guard let cg = image.shuxiCGImage, cg.width >= 64, cg.height >= 64, cg.width < 1500 else { return nil }
        guard let processor = try? loadProcessor(fileName: modelFileName) else { return nil }
        guard let outCG = await processor.process(cg) else { return nil }
        return image.shuxiCropped(to: outCG)
    }

    private func loadProcessor(fileName: String) throws -> (any ComicImageProcessingModel)? {
        if let cached = loadedModels[fileName] { return cached }
        let dir = try modelsDir()
        let compiledURL = dir.appendingPathComponent(fileName + ".mlmodelc")
        guard FileManager.default.fileExists(atPath: compiledURL.path) else { return nil }
        let metaURL = dir.appendingPathComponent(fileName + ".json")
        let info: ComicUpscaleModelInfo = (try? JSONDecoder().decode(ComicUpscaleModelInfo.self, from: Data(contentsOf: metaURL)))
            ?? (fileName == ComicUpscaleModelInfo.builtInRealESRGAN.fileName ? .builtInRealESRGAN : .builtInWaifu2x)

        let cfg = MLModelConfiguration()
        cfg.computeUnits = .all
        let mlModel = try MLModel(contentsOf: compiledURL, configuration: cfg)
        let processor: any ComicImageProcessingModel = info.type.lowercased() == "image"
            ? ComicImageCoreMLModel(model: mlModel)
            : ComicMultiArrayCoreMLModel(model: mlModel, info: info)
        loadedModels[fileName] = processor
        return processor
    }
}

final class ComicImageCoreMLModel: ComicImageProcessingModel, @unchecked Sendable {
    private let model: MLModel
    init(model: MLModel) { self.model = model }

    func process(_ image: CGImage) async -> CGImage? {
        guard let vn = try? VNCoreMLModel(for: model) else { return nil }
        let req = VNCoreMLRequest(model: vn)
        req.imageCropAndScaleOption = .scaleFill
        let handler = VNImageRequestHandler(cgImage: image, options: [:])
        try? handler.perform([req])
        guard let obs = req.results?.first as? VNPixelBufferObservation else { return nil }
        let ci = CIImage(cvImageBuffer: obs.pixelBuffer)
        return CIContext().createCGImage(ci, from: ci.extent)
    }
}

// MARK: - CoreML Float32 MultiArray 分块超分与黑白网点保留（源自 Aidoku MultiArrayModel）

final class ComicMultiArrayCoreMLModel: ComicImageProcessingModel, @unchecked Sendable {
    private let mlmodel: MLModel
    private let inputName: String
    private let outputName: String
    private let blockSize: Int
    private let shrinkSize: Int
    private let scale: Int
    private let tileOverlap: Int
    private let shape: [NSNumber]

    init(model: MLModel, info: ComicUpscaleModelInfo) {
        self.mlmodel = model
        self.inputName = info.inputName
        self.outputName = info.outputName
        self.blockSize = max(32, info.blockSize)
        self.shrinkSize = max(0, info.shrinkSize)
        self.scale = max(1, info.scale)
        self.tileOverlap = min(max(0, info.tileOverlap), self.blockSize / 2)
        self.shape = [1, 3, NSNumber(value: self.blockSize), NSNumber(value: self.blockSize)]
    }

    func process(_ image: CGImage) async -> CGImage? {
        if tileOverlap > 0 && shrinkSize == 0 {
            return await processOverlapping(image, overlap: tileOverlap)
        }
        return await processShrinkTiled(image)
    }

    private func processShrinkTiled(_ image: CGImage) async -> CGImage? {
        let width = image.width, height = image.height, channels = 4
        let validBlock = max(8, blockSize - shrinkSize * 2)
        let outWidth = width * scale, outHeight = height * scale
        let outBlockSize = validBlock * scale

        let expW = width + 2 * shrinkSize
        let expH = height + 2 * shrinkSize
        let expanded = image.comicExpanded(shrinkSize: shrinkSize, preserveGrayscale: true)
        let expPixels = expanded.pixels
        let expStride = expW * expH

        let rects = calculateRects(width: width, height: height, blockSize: validBlock)
        guard let input = try? MLMultiArray(shape: shape, dataType: .float32) else { return nil }
        let inPtr = input.dataPointer.assumingMemoryBound(to: Float32.self)
        let inStride = blockSize * blockSize

        var imgData = [UInt8](repeating: 0, count: outWidth * outHeight * channels)
        let outTileCount = outBlockSize * outBlockSize
        var tempBlock = [UInt8](repeating: 0, count: outTileCount)
        var mulBuf = [Float32](repeating: 0, count: outTileCount)
        var clipBuf = [Float32](repeating: 0, count: outTileCount)

        for rect in rects {
            if Task.isCancelled { return nil }
            let rx = Int(rect.origin.x), ry = Int(rect.origin.y)
            for ch in 0..<3 {
                let chBase = ch * inStride
                let srcBase = ch * expStride
                for yy in 0..<blockSize {
                    let sy = min(ry + yy, expH - 1)
                    for xx in 0..<blockSize {
                        let sx = min(rx + xx, expW - 1)
                        inPtr[chBase + yy * blockSize + xx] = expPixels[srcBase + sy * expW + sx]
                    }
                }
            }
            guard let pred = try? mlmodel.comicPrediction(inputName: inputName, outputName: outputName, input: input),
                  pred.count >= outTileCount * 3 else { return nil }
            let outPtr = pred.dataPointer.assumingMemoryBound(to: Float32.self)
            let origX = rx * scale, origY = ry * scale

            for ch in 0..<3 {
                Self.normalizeAccelerate(outPtr.advanced(by: ch * outTileCount), &tempBlock, count: outTileCount, mul: &mulBuf, clip: &clipBuf)
                for sy in 0..<outBlockSize {
                    let dy = origY + sy
                    guard dy >= 0 && dy < outHeight else { continue }
                    for sx in 0..<outBlockSize {
                        let dx = origX + sx
                        guard dx >= 0 && dx < outWidth else { continue }
                        imgData[(dy * outWidth + dx) * channels + ch] = tempBlock[sy * outBlockSize + sx]
                    }
                }
            }
        }

        Self.applyGrayscaleMask(expanded.grayscaleMask, to: &imgData, width: outWidth, height: outHeight, sourceWidth: width, scale: scale)
        return Self.makeCGImage(from: &imgData, width: outWidth, height: outHeight, channels: channels)
    }

    private func processOverlapping(_ image: CGImage, overlap: Int) async -> CGImage? {
        let width = image.width, height = image.height, channels = 4
        let outWidth = width * scale, outHeight = height * scale
        let outTile = blockSize * scale, outOverlap = overlap * scale
        let xStarts = tileStarts(for: width, overlap: overlap)
        let yStarts = tileStarts(for: height, overlap: overlap)

        let expanded = image.comicExpanded(shrinkSize: 0, preserveGrayscale: true)
        let src = expanded.pixels
        let srcStride = width * height
        let inStride = blockSize * blockSize
        guard let input = try? MLMultiArray(shape: shape, dataType: .float32) else { return nil }
        let inPtr = input.dataPointer.assumingMemoryBound(to: Float32.self)

        let ramp = Self.cosineRamp(length: outOverlap)
        var imgData = [UInt8](repeating: 0, count: outWidth * outHeight * channels)
        let outTileCount = outTile * outTile
        var chBuf = [UInt8](repeating: 0, count: outTileCount)
        var mulBuf = [Float32](repeating: 0, count: outTileCount)
        var clipBuf = [Float32](repeating: 0, count: outTileCount)

        for (rowIdx, oy) in yStarts.enumerated() {
            if Task.isCancelled { return nil }
            let inH = min(blockSize, height - oy)
            let outH = inH * scale
            var rowData = [UInt8](repeating: 0, count: outWidth * outH * channels)

            for (colIdx, ox) in xStarts.enumerated() {
                if Task.isCancelled { return nil }
                for ch in 0..<3 {
                    let sOff = ch * srcStride, iOff = ch * inStride
                    for yy in 0..<blockSize {
                        let sy = min(oy + yy, height - 1)
                        for xx in 0..<blockSize {
                            let sx = min(ox + xx, width - 1)
                            inPtr[iOff + yy * blockSize + xx] = src[sOff + sy * width + sx]
                        }
                    }
                }
                guard let pred = try? mlmodel.comicPrediction(inputName: inputName, outputName: outputName, input: input),
                      pred.count >= outTileCount * 3 else { return nil }
                let outPtr = pred.dataPointer.assumingMemoryBound(to: Float32.self)
                let outW = min(blockSize, width - ox) * scale

                for ch in 0..<3 {
                    Self.normalizeAccelerate(outPtr.advanced(by: ch * outTileCount), &chBuf, count: outTileCount, mul: &mulBuf, clip: &clipBuf)
                    for outY in 0..<outH {
                        let srcRow = outY * outTile, dstRow = outY * outWidth
                        for outX in 0..<outW {
                            let dstX = ox * scale + outX
                            let dstIdx = (dstRow + dstX) * channels + ch
                            let v = chBuf[srcRow + outX]
                            if colIdx > 0 && outX < outOverlap {
                                let w = ramp[outX]
                                rowData[dstIdx] = UInt8((Float(rowData[dstIdx]) * (1 - w) + Float(v) * w).rounded())
                            } else {
                                rowData[dstIdx] = v
                            }
                        }
                    }
                }
            }

            let dstOY = oy * scale
            for outY in 0..<outH {
                let dstY = dstOY + outY
                let rOff = outY * outWidth * channels
                let iOff = dstY * outWidth * channels
                if rowIdx > 0 && outY < outOverlap {
                    let w = ramp[outY]
                    for off in 0..<(outWidth * channels) where off % channels != 3 {
                        imgData[iOff + off] = UInt8((Float(imgData[iOff + off]) * (1 - w) + Float(rowData[rOff + off]) * w).rounded())
                    }
                } else {
                    imgData.replaceSubrange(iOff..<(iOff + outWidth * channels), with: rowData[rOff..<(rOff + outWidth * channels)])
                }
            }
        }

        Self.applyGrayscaleMask(expanded.grayscaleMask, to: &imgData, width: outWidth, height: outHeight, sourceWidth: width, scale: scale)
        return Self.makeCGImage(from: &imgData, width: outWidth, height: outHeight, channels: channels)
    }
}

// MARK: - vDSP 归一化、边缘镜像填充与黑白漫画保护

extension ComicMultiArrayCoreMLModel {
    private func calculateRects(width: Int, height: Int, blockSize: Int) -> [CGRect] {
        var rects: [CGRect] = []
        let numW = width / blockSize, numH = height / blockSize
        let remW = width % blockSize, remH = height % blockSize
        for i in 0..<numW {
            for j in 0..<numH { rects.append(CGRect(x: i * blockSize, y: j * blockSize, width: blockSize, height: blockSize)) }
        }
        if remW > 0 {
            for j in 0..<numH { rects.append(CGRect(x: max(0, width - blockSize), y: j * blockSize, width: blockSize, height: blockSize)) }
        }
        if remH > 0 {
            for i in 0..<numW { rects.append(CGRect(x: i * blockSize, y: max(0, height - blockSize), width: blockSize, height: blockSize)) }
        }
        if remW > 0 && remH > 0 {
            rects.append(CGRect(x: max(0, width - blockSize), y: max(0, height - blockSize), width: blockSize, height: blockSize))
        }
        return rects
    }

    private func tileStarts(for length: Int, overlap: Int) -> [Int] {
        let stride = max(8, blockSize - overlap)
        var result = [0]
        while let last = result.last, last + blockSize < length {
            result.append(last + stride)
        }
        return result
    }

    private static func cosineRamp(length: Int) -> [Float] {
        guard length > 0 else { return [] }
        return (0..<length).map { Float(0.5 - 0.5 * cos(.pi * Double($0 * 2 + 1) / Double(length * 2))) }
    }

    private static func normalizeAccelerate(
        _ src: UnsafePointer<Float32>,
        _ dst: UnsafeMutablePointer<UInt8>,
        count: Int,
        mul: inout [Float32],
        clip: inout [Float32]
    ) {
        var s: Float32 = 255, lo: Float32 = 0, hi: Float32 = 255
        vDSP_vsmul(src, 1, &s, &mul, 1, vDSP_Length(count))
        vDSP_vclip(&mul, 1, &lo, &hi, &clip, 1, vDSP_Length(count))
        vDSP_vfixu8(&clip, 1, dst, 1, vDSP_Length(count))
    }

    private static func applyGrayscaleMask(_ mask: [UInt8]?, to imgData: inout [UInt8], width: Int, height: Int, sourceWidth: Int, scale: Int) {
        guard let mask, scale > 0 else { return }
        let channels = 4
        for y in 0..<height {
            let sy = min(mask.count / max(1, sourceWidth) - 1, y / scale)
            guard sy >= 0 else { continue }
            for x in 0..<width {
                let sx = min(sourceWidth - 1, x / scale)
                guard mask[sy * sourceWidth + sx] != 0 else { continue }
                let idx = (y * width + x) * channels
                let lum = UInt8((54 * Int(imgData[idx]) + 183 * Int(imgData[idx + 1]) + 19 * Int(imgData[idx + 2]) + 128) >> 8)
                imgData[idx] = lum
                imgData[idx + 1] = lum
                imgData[idx + 2] = lum
            }
        }
    }

    private static func makeCGImage(from imgData: inout [UInt8], width: Int, height: Int, channels: Int) -> CGImage? {
        guard let buf = CFDataCreate(nil, &imgData, imgData.count),
              let provider = CGDataProvider(data: buf) else { return nil }
        let info = CGBitmapInfo.byteOrder32Big.rawValue | CGImageAlphaInfo.noneSkipLast.rawValue
        return CGImage(
            width: width, height: height, bitsPerComponent: 8, bitsPerPixel: 8 * channels,
            bytesPerRow: width * channels, space: CGColorSpaceCreateDeviceRGB(),
            bitmapInfo: CGBitmapInfo(rawValue: info), provider: provider,
            decode: nil, shouldInterpolate: true, intent: .defaultIntent
        )
    }
}

private final class ComicMLInput: MLFeatureProvider {
    let input: MLMultiArray
    let featureNames: Set<String>
    init(name: String, input: MLMultiArray) { self.input = input; self.featureNames = [name] }
    func featureValue(for featureName: String) -> MLFeatureValue? { MLFeatureValue(multiArray: input) }
}

private extension MLModel {
    func comicPrediction(inputName: String, outputName: String, input: MLMultiArray) throws -> MLMultiArray? {
        let out = try prediction(from: ComicMLInput(name: inputName, input: input))
        return out.featureValue(for: outputName)?.multiArrayValue
    }
}

private extension CGImage {
    func comicExpanded(shrinkSize: Int, preserveGrayscale: Bool) -> (pixels: [Float], grayscaleMask: [UInt8]?) {
        let clipEta8: Float = 0.00196078411
        let exW = width + 2 * shrinkSize
        let exH = height + 2 * shrinkSize

        var u8Array = [UInt8](repeating: 0, count: width * height * 4)
        u8Array.withUnsafeMutableBytes { ptr in
            let ctx = CGContext(
                data: ptr.baseAddress, width: width, height: height,
                bitsPerComponent: 8, bytesPerRow: 4 * width,
                space: CGColorSpaceCreateDeviceRGB(),
                bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue
            )
            ctx?.draw(self, in: CGRect(x: 0, y: 0, width: width, height: height))
        }

        let count = width * height
        var mask: [UInt8]? = nil
        if preserveGrayscale {
            var m = [UInt8](repeating: 0, count: count)
            for i in 0..<count {
                let off = i * 4
                let r = Int(u8Array[off]), g = Int(u8Array[off + 1]), b = Int(u8Array[off + 2])
                m[i] = max(r, max(g, b)) - min(r, min(g, b)) <= 2 ? 1 : 0
            }
            mask = m
        }

        var rArr = [Float](repeating: 0, count: count)
        var gArr = [Float](repeating: 0, count: count)
        var bArr = [Float](repeating: 0, count: count)
        u8Array.withUnsafeBufferPointer { buf in
            guard let src = buf.baseAddress else { return }
            var scale: Float = 1 / 255, eta = clipEta8
            var tmp = [Float](repeating: 0, count: count)
            vDSP_vfltu8(src, 4, &tmp, 1, vDSP_Length(count))
            vDSP_vsmsa(&tmp, 1, &scale, &eta, &rArr, 1, vDSP_Length(count))
            vDSP_vfltu8(src.advanced(by: 1), 4, &tmp, 1, vDSP_Length(count))
            vDSP_vsmsa(&tmp, 1, &scale, &eta, &gArr, 1, vDSP_Length(count))
            vDSP_vfltu8(src.advanced(by: 2), 4, &tmp, 1, vDSP_Length(count))
            vDSP_vsmsa(&tmp, 1, &scale, &eta, &bArr, 1, vDSP_Length(count))
        }

        var arr = [Float](repeating: 0, count: 3 * exW * exH)
        let channels = [rArr, gArr, bArr]
        for ch in 0..<3 {
            let srcCh = channels[ch]
            let chBase = ch * exW * exH
            for y in 0..<exH {
                let sy = min(max(0, y - shrinkSize), height - 1)
                let dstRow = chBase + y * exW
                let srcRow = sy * width
                for x in 0..<exW {
                    let sx = min(max(0, x - shrinkSize), width - 1)
                    arr[dstRow + x] = srcCh[srcRow + sx]
                }
            }
        }
        return (arr, mask)
    }
}

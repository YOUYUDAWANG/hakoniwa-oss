import UIKit
import Vision

/// 漫画气泡与扫描页 OCR 引擎（基于 Aidoku TextRecognizer：Vision 单字坐标识别 + 竖排/横排气泡连通聚类）。
@MainActor
final class ComicTextRecognizer {
    enum ReadingOrientation: Sendable {
        case vertical
        case leftToRight
        case rightToLeft
    }

    enum ObservationDirection: Sendable {
        case topToBottom
        case leftToRight
        case rightToLeft
        case unknown
    }

    struct OCRCharacter: Sendable {
        let text: String
        let boundingRect: CGRect
    }

    struct OCRObservation: Sendable {
        let text: String
        let boundingRect: CGRect
        let direction: ObservationDirection
        let confidence: Float
        let characters: [OCRCharacter]
    }

    struct Result {
        let text: String
        let fullText: String
        var charRect: CGRect
        var charRects: [CGRect]
    }

    struct ParagraphOverlay {
        struct CharHit {
            let text: String
            let rect: CGRect
        }

        struct Segment {
            let text: String
            let rect: CGRect
            let charHits: [CharHit]
        }

        let text: String
        let rect: CGRect
        let segments: [Segment]
    }

    private(set) var observations: [OCRObservation] = []
    private(set) var cachedClusters: [[Int]] = []
    private(set) var cachedOrderedClusters: [[Int]] = []
    private(set) var clusterIndexByObservation: [Int: Int] = [:]

    func reset() {
        observations = []
        cachedClusters = []
        cachedOrderedClusters = []
        clusterIndexByObservation = [:]
    }

    func loadSyntheticObservations(_ list: [OCRObservation]) {
        observations = list
        rebuildClusterCache()
    }

    func analyze(_ image: UIImage, language: String?) async {
        guard let cgImage = image.cgImage else { return }
        let recognized = await Task.detached(priority: .userInitiated) {
            await Self.recognizeObservations(in: cgImage, language: language)
        }.value
        guard !Task.isCancelled else { return }
        observations = recognized
        rebuildClusterCache()
    }

    nonisolated private static func recognizeObservations(in cgImage: CGImage, language: String?) async -> [OCRObservation] {
        var request = RecognizeTextRequest()
        request.recognitionLevel = .accurate
        var langs: [Locale.Language] = []
        if let language, !language.isEmpty {
            langs.append(Locale.Language(identifier: language))
        }
        for code in ["ja", "zh-Hans", "zh-Hant", "en-US"] {
            let loc = Locale.Language(identifier: code)
            if !langs.contains(where: { $0.minimalIdentifier == loc.minimalIdentifier }) {
                langs.append(loc)
            }
        }
        request.recognitionLanguages = langs
        request.automaticallyDetectsLanguage = true
        request.usesLanguageCorrection = true

        do {
            let results = try await request.perform(on: cgImage)
            return results.compactMap { observation in
                guard let candidate = observation.topCandidates(1).first else { return nil }
                let box = observation.boundingBox.cgRect
                let direction: ObservationDirection = {
                    if #available(iOS 26.0, *) {
                        switch observation.textDirection {
                        case .topToBottom: return .topToBottom
                        case .leftToRight: return .leftToRight
                        case .rightToLeft: return .rightToLeft
                        case .none: return .unknown
                        @unknown default: return .unknown
                        }
                    }
                    return .unknown
                }()
                let isVertical = (direction == .topToBottom) || (box.height > box.width * 1.1)
                let characters = recognizedCharacters(from: candidate, observationBox: box, isVertical: isVertical)
                let text = characters.map(\.text).joined().trimmingCharacters(in: .whitespacesAndNewlines)
                guard !text.isEmpty, !characters.isEmpty else { return nil }
                return OCRObservation(
                    text: text,
                    boundingRect: box,
                    direction: direction,
                    confidence: candidate.confidence,
                    characters: characters
                )
            }
        } catch {
            return []
        }
    }

    nonisolated private static func recognizedCharacters(
        from candidate: RecognizedText,
        observationBox: CGRect,
        isVertical: Bool
    ) -> [OCRCharacter] {
        let rawText = candidate.string
        guard !rawText.isEmpty else { return [] }
        let indices = rawText.indices.filter { rawText[$0] != "\n" && rawText[$0] != "\r" }
        guard !indices.isEmpty else { return [] }
        let total = CGFloat(indices.count)

        var characters: [OCRCharacter] = []
        characters.reserveCapacity(indices.count)
        for (pos, index) in indices.enumerated() {
            let char = rawText[index]
            let range = index..<rawText.index(after: index)
            let rect: CGRect
            if let exact = candidate.boundingBox(for: range)?.boundingBox.cgRect {
                rect = exact
            } else if isVertical {
                let step = observationBox.height / total
                rect = CGRect(
                    x: observationBox.minX,
                    y: observationBox.maxY - step * CGFloat(pos + 1),
                    width: observationBox.width,
                    height: step
                )
            } else {
                let step = observationBox.width / total
                rect = CGRect(
                    x: observationBox.minX + step * CGFloat(pos),
                    y: observationBox.minY,
                    width: step,
                    height: observationBox.height
                )
            }
            characters.append(OCRCharacter(text: String(char), boundingRect: rect))
        }
        return characters
    }
}

// MARK: - 竖排/横排气泡聚类与阅读序重排

extension ComicTextRecognizer {
    func rebuildClusterCache() {
        guard !observations.isEmpty else {
            cachedClusters = []
            cachedOrderedClusters = []
            clusterIndexByObservation = [:]
            return
        }
        let clusters = computeClusterIndices()
        cachedClusters = clusters
        cachedOrderedClusters = clusters.map(orderedClusterIndicesUncached)

        var indexMap: [Int: Int] = [:]
        for (clusterIndex, cluster) in clusters.enumerated() {
            for observationIndex in cluster {
                indexMap[observationIndex] = clusterIndex
            }
        }
        clusterIndexByObservation = indexMap
    }

    func orderedClusterForObservation(_ index: Int) -> [Int]? {
        guard let clusterIndex = clusterIndexByObservation[index],
              cachedOrderedClusters.indices.contains(clusterIndex) else { return nil }
        return cachedOrderedClusters[clusterIndex]
    }

    func orderedClusterIndices(_ indices: [Int]) -> [Int] {
        if let clusterIndex = cachedClusters.firstIndex(where: { $0 == indices }),
           cachedOrderedClusters.indices.contains(clusterIndex) {
            return cachedOrderedClusters[clusterIndex]
        }
        return orderedClusterIndicesUncached(indices)
    }

    private func orderedClusterIndicesUncached(_ indices: [Int]) -> [Int] {
        guard !indices.isEmpty else { return [] }
        let orientation = clusterOrientation(indices)
        let widths = indices.map { observations[$0].boundingRect.width }.sorted()
        let heights = indices.map { observations[$0].boundingRect.height }.sorted()
        let medianWidth = widths[widths.count / 2]
        let medianHeight = heights[heights.count / 2]

        switch orientation {
        case .vertical:
            return orderVertical(indices, columnBand: max(medianWidth * 0.52, 0.008))
        case .leftToRight:
            return orderHorizontal(indices, rowBand: max(medianHeight * 0.65, 0.010), leftToRight: true)
        case .rightToLeft:
            return orderHorizontal(indices, rowBand: max(medianHeight * 0.65, 0.010), leftToRight: false)
        }
    }

    private func computeClusterIndices() -> [[Int]] {
        var unvisited = Set(observations.indices)
        var clusters: [[Int]] = []
        while let seed = unvisited.sorted().first {
            var cluster: [Int] = []
            var queue = [seed]
            unvisited.remove(seed)
            while !queue.isEmpty {
                let current = queue.removeFirst()
                cluster.append(current)
                for neighbor in unvisited.sorted() where isContextNeighbor(current, neighbor) {
                    queue.append(neighbor)
                    unvisited.remove(neighbor)
                }
            }
            clusters.append(cluster)
        }
        return clusters
    }

    private func orderVertical(_ indices: [Int], columnBand: CGFloat) -> [Int] {
        struct Column { var centerX: CGFloat; var members: [Int] }
        var columns: [Column] = []
        let sortedByX = indices.sorted { observations[$0].boundingRect.midX > observations[$1].boundingRect.midX }

        for idx in sortedByX {
            let x = observations[idx].boundingRect.midX
            if let colIndex = columns.enumerated().min(by: { abs($0.element.centerX - x) < abs($1.element.centerX - x) })?.offset,
               abs(columns[colIndex].centerX - x) <= columnBand {
                columns[colIndex].members.append(idx)
                let count = CGFloat(columns[colIndex].members.count)
                columns[colIndex].centerX = (columns[colIndex].centerX * (count - 1) + x) / count
            } else {
                columns.append(Column(centerX: x, members: [idx]))
            }
        }
        columns.sort { $0.centerX > $1.centerX }

        var ordered: [Int] = []
        for column in columns {
            let members = column.members.sorted { lhs, rhs in
                let a = observations[lhs].boundingRect
                let b = observations[rhs].boundingRect
                // Vision 坐标原点在左下角：视觉顶部 midY 更大，故竖排从上往下需 midY 降序！
                if abs(a.midY - b.midY) > 0.004 { return a.midY > b.midY }
                return a.midX > b.midX
            }
            ordered.append(contentsOf: members)
        }
        return ordered
    }

    private func orderHorizontal(_ indices: [Int], rowBand: CGFloat, leftToRight: Bool) -> [Int] {
        struct Row { var centerY: CGFloat; var members: [Int] }
        var rows: [Row] = []
        let sortedByY = indices.sorted { observations[$0].boundingRect.midY > observations[$1].boundingRect.midY }

        for idx in sortedByY {
            let y = observations[idx].boundingRect.midY
            if let rowIndex = rows.enumerated().min(by: { abs($0.element.centerY - y) < abs($1.element.centerY - y) })?.offset,
               abs(rows[rowIndex].centerY - y) <= rowBand {
                rows[rowIndex].members.append(idx)
                let count = CGFloat(rows[rowIndex].members.count)
                rows[rowIndex].centerY = (rows[rowIndex].centerY * (count - 1) + y) / count
            } else {
                rows.append(Row(centerY: y, members: [idx]))
            }
        }
        rows.sort { $0.centerY > $1.centerY }

        var ordered: [Int] = []
        for row in rows {
            let members = row.members.sorted { lhs, rhs in
                let a = observations[lhs].boundingRect
                let b = observations[rhs].boundingRect
                if abs(a.midX - b.midX) > 0.004 {
                    return leftToRight ? (a.midX < b.midX) : (a.midX > b.midX)
                }
                return a.midY > b.midY
            }
            ordered.append(contentsOf: members)
        }
        return ordered
    }

    private func clusterOrientation(_ indices: [Int]) -> ReadingOrientation {
        guard !indices.isEmpty else { return .leftToRight }
        var verticalScore: Float = 0, ltrScore: Float = 0, rtlScore: Float = 0
        for idx in indices {
            let obs = observations[idx]
            let weight = max(obs.confidence, 0.35)
            switch obs.direction {
            case .topToBottom: verticalScore += weight
            case .leftToRight: ltrScore += weight
            case .rightToLeft: rtlScore += weight
            case .unknown:
                let box = obs.boundingRect
                if box.height > box.width * 1.1 { verticalScore += weight * 0.7 }
                else { ltrScore += weight * 0.7 }
            }
        }
        if verticalScore >= ltrScore && verticalScore >= rtlScore { return .vertical }
        if rtlScore > ltrScore { return .rightToLeft }
        return .leftToRight
    }

    private func orientation(for index: Int) -> ReadingOrientation {
        let obs = observations[index]
        switch obs.direction {
        case .topToBottom: return .vertical
        case .leftToRight: return .leftToRight
        case .rightToLeft: return .rightToLeft
        case .unknown:
            let box = obs.boundingRect
            return box.height > box.width * 1.1 ? .vertical : .leftToRight
        }
    }

    private func isContextNeighbor(_ lhs: Int, _ rhs: Int) -> Bool {
        let a = observations[lhs].boundingRect
        let b = observations[rhs].boundingRect
        let centerDistance = hypot(a.midX - b.midX, a.midY - b.midY)
        let sizeScale = max(max(a.width, a.height), max(b.width, b.height))
        guard centerDistance <= sizeScale * 3.5 else { return false }

        let xGap = max(0, max(b.minX - a.maxX, a.minX - b.maxX))
        let yGap = max(0, max(b.minY - a.maxY, a.minY - b.maxY))
        let xOverlap = overlapRatio(a.minX, a.maxX, b.minX, b.maxX, divisor: min(a.width, b.width))
        let yOverlap = overlapRatio(a.minY, a.maxY, b.minY, b.maxY, divisor: min(a.height, b.height))

        let lhsOrientation = orientation(for: lhs)
        let rhsOrientation = orientation(for: rhs)
        if lhsOrientation == .vertical && rhsOrientation == .vertical {
            let thicknessScale = max(min(a.width, a.height), min(b.width, b.height))
            let sameColumn = xOverlap > 0.45 && yGap < thicknessScale * 1.8
            let adjacentColumn = yOverlap > 0.50 && xGap < thicknessScale
            guard sameColumn || adjacentColumn else { return false }
            return centerDistance <= thicknessScale * 3.0
        }

        let sameLine = yOverlap > 0.28 && xGap < max(a.width, b.width) * 1.2
        let adjacentLine = xOverlap > 0.28 && yGap < max(a.height, b.height) * 1.6
        let sameColumn = xOverlap > 0.28 && yGap < max(a.height, b.height) * 1.2
        let adjacentColumn = yOverlap > 0.28 && xGap < max(a.width, b.width) * 1.6
        guard sameLine || adjacentLine || sameColumn || adjacentColumn else { return false }
        return lhsOrientation == rhsOrientation
            ? centerDistance <= sizeScale * 3.5
            : centerDistance <= sizeScale * 1.15
    }

    private func overlapRatio(_ a0: CGFloat, _ a1: CGFloat, _ b0: CGFloat, _ b1: CGFloat, divisor: CGFloat) -> CGFloat {
        guard divisor > 0 else { return 0 }
        return max(0, min(a1, b1) - max(a0, b0)) / divisor
    }
}

// MARK: - 坐标反查气泡片段与串行 OCR 调度器

extension ComicTextRecognizer {
    func findText(at viewPoint: CGPoint, in imageView: UIView, imageSize: CGSize) -> Result? {
        let sourceObservations = Array(observations.enumerated())
        guard !sourceObservations.isEmpty,
              let normalizedPoint = normalizedImagePoint(viewPoint, in: imageView, imageSize: imageSize) else {
            return nil
        }

        let hitCandidates = sourceObservations.filter { $0.element.boundingRect.contains(normalizedPoint) }
        let primary: (offset: Int, element: OCRObservation)? = hitCandidates.min { lhs, rhs in
            let lhsArea = lhs.element.boundingRect.width * lhs.element.boundingRect.height
            let rhsArea = rhs.element.boundingRect.width * rhs.element.boundingRect.height
            if lhsArea != rhsArea { return lhsArea < rhsArea }
            if lhs.element.confidence != rhs.element.confidence { return lhs.element.confidence > rhs.element.confidence }
            return lhs.offset < rhs.offset
        }

        guard let (primaryIndex, primaryObservation) = primary,
              !primaryObservation.characters.isEmpty,
              let bestOffset = primaryObservation.characters.firstIndex(where: { $0.boundingRect.contains(normalizedPoint) }) else {
            return nil
        }

        let anchorRect = viewRect(from: primaryObservation.boundingRect, in: imageView, imageSize: imageSize)
        let orderedCluster = orderedClusterForObservation(primaryIndex) ?? [primaryIndex]

        var lookupSlice = ""
        var charRects: [CGRect] = []
        var includeFromCurrent = false

        for clusterIndex in orderedCluster {
            let obs = observations[clusterIndex]
            let text = obs.text
            guard !text.isEmpty else { continue }
            let startOffset: Int
            if clusterIndex == primaryIndex {
                includeFromCurrent = true
                startOffset = bestOffset
            } else if includeFromCurrent {
                startOffset = 0
            } else {
                continue
            }
            guard startOffset < obs.characters.count else { continue }
            let startIndex = text.index(text.startIndex, offsetBy: startOffset)
            lookupSlice += String(text[startIndex...])
            for character in obs.characters[startOffset...] {
                charRects.append(viewRect(from: character.boundingRect, in: imageView, imageSize: imageSize))
            }
        }

        let contextText = orderedCluster
            .map { observations[$0].text }
            .joined()
            .trimmingCharacters(in: .whitespacesAndNewlines)

        return Result(
            text: lookupSlice,
            fullText: contextText.isEmpty ? primaryObservation.text : contextText,
            charRect: anchorRect,
            charRects: charRects
        )
    }

    func paragraphOverlays(in boundsSize: CGSize, imageSize: CGSize) -> [ParagraphOverlay] {
        guard boundsSize.width > 1, boundsSize.height > 1, imageSize.width > 1, imageSize.height > 1 else { return [] }
        let clusters = cachedClusters
        guard !clusters.isEmpty else { return [] }

        return clusters.compactMap { cluster -> ParagraphOverlay? in
            let indices = orderedClusterIndices(cluster)
            var mergedRect: CGRect = .null
            for index in indices {
                mergedRect = mergedRect.union(observations[index].boundingRect)
            }
            guard !mergedRect.isNull, !mergedRect.isEmpty else { return nil }
            let overlayRect = viewRect(from: mergedRect, boundsSize: boundsSize, imageSize: imageSize)
            guard overlayRect.width > 12, overlayRect.height > 8 else { return nil }

            struct SegmentBuild { let text: String; let rect: CGRect; let charRects: [CGRect] }
            let segmentBuilds = indices.compactMap { index -> SegmentBuild? in
                let observation = observations[index]
                let text = observation.text.trimmingCharacters(in: .whitespacesAndNewlines)
                guard !text.isEmpty else { return nil }
                let rect = viewRect(from: observation.boundingRect, boundsSize: boundsSize, imageSize: imageSize)
                guard !rect.isNull, !rect.isEmpty else { return nil }
                let charRects = observation.characters.map { viewRect(from: $0.boundingRect, boundsSize: boundsSize, imageSize: imageSize) }
                guard !charRects.isEmpty else { return nil }
                return SegmentBuild(text: text, rect: rect, charRects: charRects)
            }

            let mergedText = segmentBuilds.map(\.text).joined().trimmingCharacters(in: .whitespacesAndNewlines)
            guard !mergedText.isEmpty else { return nil }

            var currentOffset = 0
            let segments = segmentBuilds.map { segment -> ParagraphOverlay.Segment in
                let startOffset = currentOffset
                currentOffset += segment.text.count
                let charHits = segment.charRects.enumerated().compactMap { idx, rect -> ParagraphOverlay.CharHit? in
                    let globalOffset = startOffset + idx
                    guard globalOffset < mergedText.count else { return nil }
                    let sliceStart = mergedText.index(mergedText.startIndex, offsetBy: globalOffset)
                    let slice = String(mergedText[sliceStart...])
                    guard !slice.isEmpty else { return nil }
                    return ParagraphOverlay.CharHit(text: slice, rect: rect)
                }
                return ParagraphOverlay.Segment(text: segment.text, rect: segment.rect, charHits: charHits)
            }

            return ParagraphOverlay(
                text: mergedText,
                rect: overlayRect.insetBy(dx: -3, dy: -2),
                segments: segments
            )
        }
    }

    private func normalizedImagePoint(_ viewPoint: CGPoint, in imageView: UIView, imageSize: CGSize) -> CGPoint? {
        let viewSize = imageView.bounds.size
        guard viewSize.width > 0, viewSize.height > 0, imageSize.width > 0, imageSize.height > 0 else { return nil }
        let scale = min(viewSize.width / imageSize.width, viewSize.height / imageSize.height)
        let scaledW = imageSize.width * scale
        let scaledH = imageSize.height * scale
        let imageRect = CGRect(x: (viewSize.width - scaledW) / 2, y: (viewSize.height - scaledH) / 2, width: scaledW, height: scaledH)
        guard imageRect.contains(viewPoint), imageRect.width > 0, imageRect.height > 0 else { return nil }
        return CGPoint(
            x: (viewPoint.x - imageRect.origin.x) / imageRect.width,
            y: 1 - (viewPoint.y - imageRect.origin.y) / imageRect.height
        )
    }

    private func viewRect(from normalizedRect: CGRect, in imageView: UIView, imageSize: CGSize) -> CGRect {
        viewRect(from: normalizedRect, boundsSize: imageView.bounds.size, imageSize: imageSize)
    }

    private func viewRect(from normalizedRect: CGRect, boundsSize: CGSize, imageSize: CGSize) -> CGRect {
        let scale = min(boundsSize.width / max(1, imageSize.width), boundsSize.height / max(1, imageSize.height))
        let scaledW = imageSize.width * scale
        let scaledH = imageSize.height * scale
        let offsetX = (boundsSize.width - scaledW) / 2
        let offsetY = (boundsSize.height - scaledH) / 2
        return CGRect(
            x: offsetX + normalizedRect.origin.x * scaledW,
            y: offsetY + (1 - normalizedRect.origin.y - normalizedRect.height) * scaledH,
            width: normalizedRect.width * scaledW,
            height: normalizedRect.height * scaledH
        )
    }
}

private actor ComicTextAnalysisQueue {
    static let shared = ComicTextAnalysisQueue()
    private var isRunning = false
    private var waiters: [CheckedContinuation<Void, Never>] = []

    func run(_ operation: () async -> Void) async {
        if !isRunning {
            isRunning = true
        } else {
            await withCheckedContinuation { waiters.append($0) }
        }
        await operation()
        if waiters.isEmpty {
            isRunning = false
        } else {
            waiters.removeFirst().resume()
        }
    }
}

@MainActor
enum ComicTextAnalysisScheduler {
    static func cancel(task: inout Task<Void, Never>?, recognizer: ComicTextRecognizer?) {
        task?.cancel()
        task = nil
        recognizer?.reset()
    }

    static func schedule(
        task: inout Task<Void, Never>?,
        recognizer: inout ComicTextRecognizer?,
        image: UIImage?,
        language: String?,
        onFinish: @MainActor @escaping () -> Void
    ) {
        task?.cancel()
        guard let image else {
            recognizer?.reset()
            task = nil
            return
        }
        let runRecognizer = ComicTextRecognizer()
        recognizer = runRecognizer
        task = Task { [weak runRecognizer] in
            await ComicTextAnalysisQueue.shared.run {
                guard !Task.isCancelled, let runRecognizer else { return }
                await runRecognizer.analyze(image, language: language)
                guard !Task.isCancelled else { return }
                onFinish()
            }
        }
    }
}

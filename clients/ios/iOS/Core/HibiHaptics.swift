import UIKit

/// 克制的原生触觉反馈：只用于明确的状态切换、成功确认与轻量手势，绝不嘈杂。
@MainActor
enum HibiHaptics {
    static func selection() {
        let gen = UISelectionFeedbackGenerator()
        gen.selectionChanged()
    }

    static func light() {
        let gen = UIImpactFeedbackGenerator(style: .light)
        gen.impactOccurred()
    }

    static func medium() {
        let gen = UIImpactFeedbackGenerator(style: .medium)
        gen.impactOccurred()
    }

    static func success() {
        let gen = UINotificationFeedbackGenerator()
        gen.notificationOccurred(.success)
    }

    static func result(_ succeeded: Bool) {
        UINotificationFeedbackGenerator().notificationOccurred(succeeded ? .success : .error)
    }

    static func warning() {
        let gen = UINotificationFeedbackGenerator()
        gen.notificationOccurred(.warning)
    }
}

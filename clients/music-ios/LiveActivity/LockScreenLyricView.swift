import AppIntents
import SwiftUI
import WidgetKit

/// Ultra-minimal Lock Screen Lyric Strip (opt-in only; System Native Now Playing handles cover, title & controls).
/// Deliberately omits duplicate cover art, song title, progress bar & transport buttons so it never fights iOS Now Playing.
struct LockScreenLyricView: View {
    let state: YinqiLiveActivityAttributes.ContentState
    @Environment(\.activityFamily) private var activityFamily

    var body: some View {
        if activityFamily == .small {
            smallFamilyContent
        } else {
            standardLockScreenContent
        }
    }

    private var primaryLyricLine: String {
        let trimmed = state.lyricText.trimmingCharacters(in: .whitespacesAndNewlines)
        if !trimmed.isEmpty { return trimmed }
        if let next = state.nextLyricText?.trimmingCharacters(in: .whitespacesAndNewlines), !next.isEmpty {
            return next
        }
        return "♪ 聆听中"
    }

    private var showsNextAsSecondary: Bool {
        !state.lyricText.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
    }

    private var standardLockScreenContent: some View {
        VStack(alignment: .center, spacing: 3) {
            Text(primaryLyricLine)
                .font(.system(size: 16.5, weight: .bold))
                .tracking(-0.2)
                .foregroundStyle(.white)
                .shadow(color: .black.opacity(0.55), radius: 3.5, y: 1)
                .multilineTextAlignment(.center)
                .lineLimit(2)
                .minimumScaleFactor(0.9)
                .fixedSize(horizontal: false, vertical: true)
                .contentTransition(.opacity)

            if let sub = state.lyricSub, !sub.isEmpty {
                Text(sub)
                    .font(.system(size: 12.5, weight: .medium))
                    .foregroundStyle(.white.opacity(0.86))
                    .shadow(color: .black.opacity(0.45), radius: 2.5, y: 1)
                    .multilineTextAlignment(.center)
                    .lineLimit(1)
            } else if showsNextAsSecondary, let next = state.nextLyricText, !next.isEmpty {
                Text(next)
                    .font(.system(size: 12))
                    .foregroundStyle(.white.opacity(0.68))
                    .shadow(color: .black.opacity(0.40), radius: 2.5, y: 1)
                    .multilineTextAlignment(.center)
                    .lineLimit(1)
            }
        }
        .frame(maxWidth: .infinity)
        .padding(.horizontal, 18)
        .padding(.vertical, 12)
        .background(
            RoundedRectangle(cornerRadius: 18, style: .continuous)
                .fill(Color.black.opacity(0.32))
                .overlay(
                    RoundedRectangle(cornerRadius: 18, style: .continuous)
                        .strokeBorder(.white.opacity(0.12), lineWidth: 0.5)
                )
        )
    }

    private var smallFamilyContent: some View {
        VStack(alignment: .leading, spacing: 2) {
            Text(primaryLyricLine)
                .font(.system(size: 13.5, weight: .bold))
                .foregroundStyle(.white)
                .shadow(color: .black.opacity(0.45), radius: 2, y: 1)
                .lineLimit(2)
            if let sub = state.lyricSub, !sub.isEmpty {
                Text(sub)
                    .font(.system(size: 11))
                    .foregroundStyle(.white.opacity(0.82))
                    .lineLimit(1)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(.horizontal, 12)
        .padding(.vertical, 8)
    }
}

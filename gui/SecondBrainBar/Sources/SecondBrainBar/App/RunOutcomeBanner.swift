import SwiftUI

/// A completed build's notice.
struct RunOutcomeBanner: View {
    let notice: BuildRun
    let onDismiss: () -> Void

    var body: some View {
        NoticeBanner(headline: notice.headline, reason: notice.reason,
                     symbolName: notice.symbolName, tint: notice.tint, onDismiss: onDismiss)
    }
}

extension BuildRun {
    var headline: String {
        switch outcome {
        case .failed: return "Build failed"
        case .capped: return "Build stopped early"
        case .partial, .ok, .stopped: return "Build incomplete"
        }
    }

    /// Failure and partial endings differ in shape, not only color.
    var symbolName: String {
        outcome == .failed ? "xmark.octagon.fill" : "exclamationmark.triangle.fill"
    }

    var tint: Color {
        outcome == .failed ? Theme.Colors.danger : Theme.Colors.accentAmber
    }

}

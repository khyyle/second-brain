import SwiftUI

/// Footer left slot: live pipeline status when a run is active, otherwise
/// the vault metrics once a snapshot has reported them. A build's line carries
/// its Stop, so the control sits with the progress it ends and is in reach from
/// every tab.
struct FooterStatus: View {
    @EnvironmentObject private var store: PipelineStore

    var body: some View {
        Group {
            if store.isActive {
                TimelineView(.periodic(from: .now, by: 1)) { context in
                    VStack(alignment: .leading, spacing: 2) {
                        ForEach([store.ingestStatus, store.buildStatus].compactMap { $0 }) { status in
                            HStack(spacing: 6) {
                                if status.queued {
                                    Image(systemName: "clock").font(.system(size: 10))
                                } else {
                                    ProgressView().controlSize(.small).scaleEffect(0.7)
                                }
                                Text(status.footerDetail(at: context.date))
                                    .font(Theme.Font.meta(10.5))
                                    .monospacedDigit()
                                if status.kind == "build" {
                                    Button(status.stopRequested ? "Stopping" : "Stop") {
                                        store.requestStop(jobID: status.id)
                                    }
                                    .buttonStyle(PillButton(.destructive, minHitHeight: 32))
                                    .accessibilityLabel(status.stopRequested ? "Stopping build" : "Stop build")
                                    .disabled(status.stopRequested)
                                }
                            }
                            .foregroundStyle(Theme.Colors.textSecondary)
                        }
                    }
                }
            } else if store.hasState {
                Text("\(store.stagedForBuild.count) staged · \(store.builtCount) built")
                    .font(Theme.Font.meta(10.5))
                    .foregroundStyle(Theme.Colors.textTertiary)
                    .monospacedDigit()
                    .fixedSize()
                    .lineLimit(1)
            }
        }
    }

}

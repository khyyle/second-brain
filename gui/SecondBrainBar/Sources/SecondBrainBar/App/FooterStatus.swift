import SwiftUI

struct FooterStatus: View {
    @EnvironmentObject private var store: PipelineStore
    @EnvironmentObject private var updates: UpdateController

    var body: some View {
        Group {
            if let build = store.buildStatus {
                TimelineView(.periodic(from: .now, by: 1)) { context in
                    HStack(spacing: 6) {
                        if build.queued {
                            Image(systemName: "clock").font(.system(size: 10))
                        } else {
                            ProgressView().controlSize(.small).scaleEffect(0.7)
                        }
                        Text(build.footerDetail(at: context.date))
                        if build.kind == "build" {
                            Button(build.stopRequested ? "Stopping" : "Stop") {
                                store.requestStop(jobID: build.id)
                            }
                            .buttonStyle(PillButton(.destructive, minHitHeight: 32))
                            .accessibilityLabel(build.stopRequested ? "Stopping build" : "Stop build")
                            .disabled(build.stopRequested)
                        }
                    }
                }
            } else if updates.showsRestart {
                UpdateAction(restart: updates.restart)
            } else if store.hasState {
                Text("\(store.stagedForBuild.count) staged · \(store.builtCount) built")
                    .foregroundStyle(Theme.Colors.textTertiary)
                    .fixedSize()
            }
        }
        .font(Theme.Font.meta(10.5))
        .foregroundStyle(Theme.Colors.textSecondary)
        .monospacedDigit()
        .lineLimit(1)
        .truncationMode(.middle)
    }
}

import SwiftUI

/// Parse, triage, and build can be active together. Only the build has a Stop button.
struct FooterStatus: View {
    @EnvironmentObject private var store: PipelineStore

    var body: some View {
        let parse = store.parseDetail
        let chat = store.triageStatus?.current_source
        VStack(alignment: .leading, spacing: 2) {
            if let parse {
                Label(parse, systemImage: "doc.text")
                    .help(parse)
            }
            if let chat {
                Label("Triaging \((chat as NSString).lastPathComponent)", systemImage: "text.magnifyingglass")
                    .help(chat)
            }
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
            } else if parse == nil, chat == nil, store.hasState {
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

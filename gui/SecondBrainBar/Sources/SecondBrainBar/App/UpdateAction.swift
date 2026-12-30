import SwiftUI

struct UpdateAction: View {
    @EnvironmentObject private var updates: UpdateController
    @EnvironmentObject private var store: PipelineStore

    static let title = "Restart to update"
    static let icon = "arrow.down.circle.fill"

    var body: some View {
        if store.buildStatus == nil && updates.showsRestart {
            Group {
                if updates.phase == .restarting {
                    ProgressView().controlSize(.mini)
                        .accessibilityLabel("Restarting")
                } else {
                    IconAction(systemName: Self.icon, help: Self.title,
                               restTint: Theme.Colors.success, action: updates.restart)
                }
            }
            .frame(width: 24)
        }
    }
}

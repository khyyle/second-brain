import SwiftUI

struct UpdateAction: View {
    @EnvironmentObject private var updates: UpdateController
    let restart: () -> Void

    var body: some View {
        if updates.phase == .restarting {
            HStack(spacing: 6) {
                ProgressView().controlSize(.mini)
                Text("Restarting…").font(Theme.Font.meta(10.5))
            }
            .frame(minHeight: 32)
            .accessibilityElement(children: .combine)
        } else {
            Button(action: restart) {
                Label("Update and Restart", systemImage: "arrow.clockwise")
            }
            .buttonStyle(PillButton(.confirm, minHitHeight: 32))
            .help("Install the downloaded update and reopen Second Brain")
        }
    }
}

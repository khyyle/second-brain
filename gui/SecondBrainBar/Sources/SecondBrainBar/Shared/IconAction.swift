import SwiftUI

/// Footer icon with a hit area that extends into the surrounding padding.
struct IconAction: View {
    let systemName: String
    let help: String
    var restTint: Color = Theme.Colors.textSecondary
    let action: () -> Void
    @State private var hovering = false

    var body: some View {
        Button(action: action) {
            Label(help, systemImage: systemName)
                .labelStyle(.iconOnly)
                .font(.system(size: 12))
                .foregroundStyle(hovering ? Theme.Colors.textPrimary : restTint)
                .frame(width: 32, height: 32)
                .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .help(help)
        .onHover { hovering = $0 }
        .frame(width: 15, height: 15)
    }
}

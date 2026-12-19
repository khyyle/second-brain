import SwiftUI

extension Notification.Name {
    /// Posted when the menu-bar panel comes to the front.
    static let panelDidShow = Notification.Name("SecondBrainPanelDidShow")
    static let panelDidHide = Notification.Name("SecondBrainPanelDidHide")
}

extension View {
    /// Run `action` each time the view receives a `.panelDidShow` notification.
    func onPanelShow(_ action: @escaping () -> Void) -> some View {
        onReceive(NotificationCenter.default.publisher(for: .panelDidShow)) { _ in action() }
    }
}

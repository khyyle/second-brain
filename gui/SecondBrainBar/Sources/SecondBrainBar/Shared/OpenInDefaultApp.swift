import AppKit

/// Ask macOS to open the URL in its default application.
func openInDefaultApp(_ url: URL) {
    NSWorkspace.shared.open(url)
}
